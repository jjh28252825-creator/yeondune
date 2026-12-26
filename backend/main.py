"""연두네(yeondune) 중계 서버 — FastAPI 진입점.

구성
- 대표 로그인 / API 키 인증
- 조직(직원) 관리
- 채팅방(전체 피드 / 부서 단톡방 / 1:1 / 회의실) 및 메시지
- 직원 AI 릴레이 대기열 (pending → reply → incoming_replies → reply-ack)
- 공유 지식 CRUD
- 전자결재 (기안 → 팀 합의 → 부서장 승인 → 대표 최종 결정)
"""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware

import config
import gemini_bot
from auth import (
    AuthContext,
    check_login_throttle,
    clear_login_failures,
    create_session_token,
    record_login_failure,
    require_auth,
    require_ceo,
    revoke_session_token,
    verify_ceo_password,
)
from db import db_session, init_db, now_iso, row_dict, rows_list
from models import (
    ApprovalAction,
    ApprovalCreate,
    EmployeeCreate,
    EmployeeUpdate,
    KnowledgeCreate,
    KnowledgeUpdate,
    LoginIn,
    MessageCreate,
    ReplyAck,
    ReplyCreate,
    RoomCreate,
    RoomUpdate,
)

ROOM_TYPE_LABELS = {
    "feed": "전체 피드",
    "dept": "부서 단톡방",
    "dm": "1:1 대화",
    "meeting": "회의실",
}

APPROVAL_STATUS_LABELS = {
    "draft": "기안",
    "team_review": "팀 합의 중",
    "lead_approved": "부서장 승인 완료 (대표 결재 대기)",
    "approved": "승인",
    "rejected": "반려",
    "hold": "보류",
    "conditional": "조건부 승인",
}

FINAL_ACTIONS = {"approved", "rejected", "hold", "conditional"}
COMMENT_REQUIRED_ACTIONS = {"rejected", "hold", "conditional"}

APPROVAL_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"team_review"},
    "team_review": {"lead_approved"},
    "lead_approved": {"approved", "rejected", "hold", "conditional"},
    "hold": {"team_review", "approved", "rejected", "conditional"},
    "conditional": {"approved", "rejected"},
    "approved": set(),
    "rejected": set(),
}

ACTION_ALIASES = {
    "submit": "team_review",
    "lead_approve": "lead_approved",
}

MENTION_ALL_WORDS = {"전체", "모두", "all", "everyone"}
MENTION_PATTERN = re.compile(r"@([가-힣A-Za-z0-9_]+)")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="연두네 중계 서버",
    description=(
        "연두네 AI 회사(대표 정호 · 5단계 공정 파이프라인 5인 조직: "
        "제미나이·뮤즈 1·뮤즈 2·햇살·와플)의 중계 API"
    ),
    version="1.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# 공통 직렬화 / 헬퍼
# ---------------------------------------------------------------------------


def _utc_from_epoch(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_json_list(raw: Any) -> list:
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (TypeError, ValueError):
        return []


def _employee_public(row: Any) -> dict:
    d = row_dict(row)
    d["is_manager"] = bool(d.get("is_manager"))
    return d


def _get_employee(conn, employee_id: int):
    return conn.execute("SELECT * FROM employees WHERE id = ?", (employee_id,)).fetchone()


def _get_room(conn, room_id: int):
    return conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()


def _room_public(conn, row) -> dict:
    d = row_dict(row)
    d["participant_ids"] = _parse_json_list(d.get("participant_ids"))
    d["type_label"] = ROOM_TYPE_LABELS.get(d["type"], d["type"])

    if d["type"] == "dept":
        members = conn.execute(
            "SELECT id, name, role, emoji, color, status FROM employees WHERE department = ? ORDER BY id",
            (d["department"],),
        ).fetchall()
    elif d["type"] == "meeting":
        ids = d["participant_ids"]
        members = []
        for eid in ids:
            m = conn.execute(
                "SELECT id, name, role, emoji, color, status FROM employees WHERE id = ?", (eid,)
            ).fetchone()
            if m:
                members.append(m)
    elif d["type"] == "feed":
        members = conn.execute(
            "SELECT id, name, role, emoji, color, status FROM employees WHERE status = 'active' ORDER BY id"
        ).fetchall()
    else:  # dm
        members = []
        if d.get("employee_id"):
            m = conn.execute(
                "SELECT id, name, role, emoji, color, status FROM employees WHERE id = ?", (d["employee_id"],)
            ).fetchone()
            if m:
                members.append(m)
    d["participants"] = [row_dict(m) for m in members]

    last = conn.execute(
        "SELECT id, sender_name, sender_type, content, created_at FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT 1",
        (d["id"],),
    ).fetchone()
    d["last_message"] = row_dict(last)
    d["message_count"] = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ?", (d["id"],)
    ).fetchone()["c"]
    return d


def _message_public(conn, row) -> dict:
    d = row_dict(row)
    d["mentions"] = _parse_json_list(d.get("mentions"))
    emoji = None
    color = None
    if d.get("sender_id"):
        emp = conn.execute("SELECT emoji, color FROM employees WHERE id = ?", (d["sender_id"],)).fetchone()
        if emp:
            emoji, color = emp["emoji"], emp["color"]
    if not emoji:
        emoji = {"ceo": "👔", "manager": "🌟", "system": "⚙️"}.get(d["sender_type"], "🤖")
    d["sender_emoji"] = emoji
    d["sender_color"] = color or ("#FEE500" if d["sender_type"] == "ceo" else "#8BC34A")
    return d


def _queue_public(row) -> dict:
    d = row_dict(row)
    return {
        "queue_id": d["queue_id"],
        "queue_status": d["queue_status"],
        "queued_at": d["queued_at"],
        "message_id": d["message_id"],
        "room_id": d["room_id"],
        "room_name": d["room_name"],
        "room_type": d["room_type"],
        "sender_type": d["sender_type"],
        "sender_id": d["sender_id"],
        "sender_name": d["sender_name"],
        "content": d["content"],
        "mentions": _parse_json_list(d.get("mentions")),
        "parent_id": d["parent_id"],
        "created_at": d["created_at"],
    }


def _incoming_public(row) -> dict:
    d = row_dict(row)
    return d


PENDING_SELECT = """
SELECT q.id AS queue_id, q.status AS queue_status, q.created_at AS queued_at,
       m.id AS message_id, m.room_id AS room_id, r.name AS room_name, r.type AS room_type,
       m.sender_type AS sender_type, m.sender_id AS sender_id, m.sender_name AS sender_name,
       m.content AS content, m.mentions AS mentions, m.parent_id AS parent_id, m.created_at AS created_at
FROM relay_queue q
JOIN messages m ON m.id = q.message_id
JOIN rooms r ON r.id = q.room_id
"""


def _find_pending_queue(conn, queue_id: int):
    row = conn.execute(PENDING_SELECT + " WHERE q.id = ?", (queue_id,)).fetchone()
    return row


def _approval_public(conn, row, include_history: bool = False) -> dict:
    d = row_dict(row)
    d["status_label"] = APPROVAL_STATUS_LABELS.get(d["status"], d["status"])
    d["is_final"] = d["status"] in {"approved", "rejected"}
    d["can_ceo_decide"] = d["status"] in {"lead_approved", "hold", "conditional"}
    d["history"] = []
    if include_history:
        hist = conn.execute(
            "SELECT * FROM approval_history WHERE approval_id = ? ORDER BY id", (d["id"],)
        ).fetchall()
        d["history"] = rows_list(hist)
    return d


def _resolve_mention_tokens(conn, content: str) -> tuple[set[int], bool]:
    """본문의 @이름 / @전체 멘션을 해석해 (직원 ID 집합, 전체 여부) 반환.

    `뮤즈 1` 처럼 공백이 들어간 직원 이름도 `@뮤즈 1` 로 멘션할 수 있도록
    직원 이름 전체를 본문에서 직접 찾아 매칭한다.
    """
    ids: set[int] = set()
    everyone = False
    text = content or ""
    tokens = MENTION_PATTERN.findall(text)
    employees = conn.execute("SELECT id, name FROM employees").fetchall()
    by_name = {e["name"]: e["id"] for e in employees}
    for token in tokens:
        if token in MENTION_ALL_WORDS:
            everyone = True
        elif token in by_name:
            ids.add(by_name[token])
    for e in employees:
        name = e["name"]
        if not any(ch.isspace() for ch in name):
            continue  # 공백 없는 이름은 위 토큰 매칭으로 이미 처리됨
        pattern = re.compile(r"@" + re.escape(name) + r"(?![0-9A-Za-z가-힣_])")
        if pattern.search(text):
            ids.add(e["id"])
    return ids, everyone


def _resolve_targets(
    conn,
    room,
    sender_type: str,
    sender_id: int | None,
    mention_ids: set[int],
    recipient_ids: set[int],
    mention_all: bool,
    sender_name: str | None = None,
) -> list[int]:
    """메시지를 전달(대기열 적재)할 활성 직원 ID 목록 결정."""
    active_rows = conn.execute("SELECT id FROM employees WHERE status = 'active'").fetchall()
    active_ids = {r["id"] for r in active_rows}
    all_ids = {r["id"] for r in conn.execute("SELECT id FROM employees").fetchall()}

    requested = mention_ids | recipient_ids
    unknown = requested - all_ids
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"존재하지 않는 대상 직원 ID가 포함되어 있습니다: {sorted(unknown)}",
        )

    if mention_all:
        targets = set(active_ids)
    elif requested:
        targets = set(requested)
    elif room["type"] == "dm":
        targets = {room["employee_id"]} if room["employee_id"] else set()
    elif room["type"] == "dept":
        rows = conn.execute(
            "SELECT id FROM employees WHERE status = 'active' AND department = ?", (room["department"],)
        ).fetchall()
        targets = {r["id"] for r in rows}
    elif room["type"] == "meeting":
        participants = {int(x) for x in _parse_json_list(room["participant_ids"]) if str(x).isdigit()}
        targets = participants if participants else set(active_ids)
    else:  # feed
        targets = set(active_ids)

    if sender_type == "employee" and sender_id:
        targets.discard(sender_id)
    elif sender_type == "manager" and sender_name:
        # 총괄 매니저(햇살)는 직원 명부에도 있으므로, 매니저 본인 명의의 메시지가
        # 자기 대기열로 되돌아오지 않게 이름이 같은 직원 행은 제외한다.
        me = conn.execute("SELECT id FROM employees WHERE name = ?", (sender_name,)).fetchone()
        if me is not None:
            targets.discard(me["id"])
    return sorted(targets & active_ids)


# ---------------------------------------------------------------------------
# 기본 / 상태 확인
# ---------------------------------------------------------------------------


@app.get("/")
def root():
    return {
        "service": "연두네 중계 서버",
        "company": config.COMPANY_NAME,
        "docs": "/docs",
        "health": "/healthz",
    }


@app.get("/healthz")
def healthz():
    return {"status": "ok", "company": config.COMPANY_NAME}


@app.get("/api/bot/status")
def bot_status(auth: AuthContext = Depends(require_auth)):
    """Gemini 자동 답장 엔진 상태. 키 값은 절대 포함하지 않는다."""
    return gemini_bot.get_status()


# ---------------------------------------------------------------------------
# 인증
# ---------------------------------------------------------------------------


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request):
    client_key = getattr(getattr(request, "client", None), "host", "unknown") or "unknown"
    check_login_throttle(client_key)
    if not verify_ceo_password(body.password):
        record_login_failure(client_key)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="비밀번호가 올바르지 않습니다.")
    clear_login_failures(client_key)
    token, payload = create_session_token()
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": _utc_from_epoch(payload["exp"]),
        "expires_in": payload["exp"] - payload["iat"],
        "user": {"name": config.CEO_NAME, "role": "ceo", "role_label": "대표"},
        "company": config.COMPANY_NAME,
    }


@app.get("/api/auth/me")
def auth_me(auth: AuthContext = Depends(require_auth)):
    return {
        "authenticated": True,
        "auth_type": auth.kind,
        "name": auth.name,
        "role": "ceo" if auth.kind == "ceo" else "api",
        "role_label": "대표" if auth.kind == "ceo" else "API 직원",
        "company": config.COMPANY_NAME,
    }


@app.post("/api/auth/logout")
def logout(auth: AuthContext = Depends(require_auth)):
    if auth.kind == "ceo" and auth.jti:
        revoke_session_token({"jti": auth.jti, "exp": auth.exp})
    return {"status": "ok", "message": "로그아웃되었습니다."}


@app.get("/api/company")
def company_info(auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
        active = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'active'").fetchone()["c"]
        rooms = conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"]
    return {
        "name": config.COMPANY_NAME,
        "business": config.COMPANY_BUSINESS,
        "ceo": {
            "name": config.CEO_NAME,
            "role": "대표 (최종 의사결정 · 결재 승인 · 네이버 앱 발행)",
        },
        "manager": {
            "name": config.MANAGER_NAME,
            "role": (
                "총괄 매니저 · 4단계 영상 제작 (풀HD 영상 렌더링 · 전체 진행 관리 · "
                "유튜브/인스타/스레드/LINE 업로드 총괄)"
            ),
        },
        "max_employees": config.max_employees(),
        "employee_count": {"total": total, "active": active},
        "room_count": rooms,
    }


# ---------------------------------------------------------------------------
# 조직 / 직원 관리
# ---------------------------------------------------------------------------


@app.get("/api/employees")
def list_employees(
    status_filter: Literal["active", "inactive", "all"] = Query(default="all", alias="status"),
    department: str | None = None,
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        sql = "SELECT * FROM employees WHERE 1=1"
        params: list[Any] = []
        if status_filter != "all":
            sql += " AND status = ?"
            params.append(status_filter)
        if department:
            sql += " AND department = ?"
            params.append(department)
        sql += " ORDER BY id"
        rows = conn.execute(sql, params).fetchall()
        employees = [_employee_public(r) for r in rows]
    return {"count": len(employees), "employees": employees}


@app.post("/api/employees", status_code=status.HTTP_201_CREATED)
def create_employee(body: EmployeeCreate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        limit = config.max_employees()
        total = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
        if limit and total >= limit:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"직원 정원(최대 {limit}명)에 도달했습니다. MAX_EMPLOYEES 환경변수로 확장할 수 있습니다.",
            )
        dup = conn.execute("SELECT id FROM employees WHERE name = ?", (body.name,)).fetchone()
        if dup:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"'{body.name}' 이름의 직원이 이미 있습니다.")
        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO employees
               (name, role, department, description, status, emoji, color, is_manager, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.name,
                body.role,
                body.department,
                body.description,
                body.status,
                body.emoji or "🙂",
                body.color,
                1 if body.is_manager else 0,
                ts,
                ts,
            ),
        )
        row = _get_employee(conn, cur.lastrowid)
        return _employee_public(row)


@app.get("/api/employees/{employee_id}")
def get_employee(employee_id: int, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = _get_employee(conn, employee_id)
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        return _employee_public(row)


@app.patch("/api/employees/{employee_id}")
def update_employee(employee_id: int, body: EmployeeUpdate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = _get_employee(conn, employee_id)
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        fields: dict[str, Any] = body.model_dump(exclude_unset=True)
        if not fields:
            return _employee_public(row)
        if "name" in fields and fields["name"]:
            dup = conn.execute(
                "SELECT id FROM employees WHERE name = ? AND id != ?", (fields["name"], employee_id)
            ).fetchone()
            if dup:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail=f"'{fields['name']}' 이름의 직원이 이미 있습니다."
                )
        if "is_manager" in fields:
            fields["is_manager"] = 1 if fields["is_manager"] else 0
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE employees SET {cols} WHERE id = ?", [*fields.values(), employee_id])
        return _employee_public(_get_employee(conn, employee_id))


@app.delete("/api/employees/{employee_id}")
def deactivate_employee(employee_id: int, auth: AuthContext = Depends(require_auth)):
    """직원을 삭제하지 않고 비활성화(inactive) 처리한다."""
    with db_session() as conn:
        row = _get_employee(conn, employee_id)
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        conn.execute(
            "UPDATE employees SET status = 'inactive', updated_at = ? WHERE id = ?", (now_iso(), employee_id)
        )
        return {
            "status": "ok",
            "message": "직원이 비활성화되었습니다.",
            "employee": _employee_public(_get_employee(conn, employee_id)),
        }


# ---------------------------------------------------------------------------
# 채팅방
# ---------------------------------------------------------------------------


@app.get("/api/rooms")
def list_rooms(
    room_type: Literal["feed", "dept", "dm", "meeting"] | None = Query(default=None, alias="type"),
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        sql = "SELECT * FROM rooms"
        params: list[Any] = []
        if room_type:
            sql += " WHERE type = ?"
            params.append(room_type)
        sql += (
            " ORDER BY CASE type WHEN 'feed' THEN 1 WHEN 'dept' THEN 2 WHEN 'dm' THEN 3 ELSE 4 END, id"
        )
        rows = conn.execute(sql, params).fetchall()
        rooms = [_room_public(conn, r) for r in rows]
    return {"count": len(rooms), "rooms": rooms}


@app.post("/api/rooms", status_code=status.HTTP_201_CREATED)
def create_room(body: RoomCreate, response: Response, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        ts = now_iso()
        created_by = body.created_by or auth.name
        t = body.type

        if t == "feed":
            existing = conn.execute("SELECT * FROM rooms WHERE type = 'feed' LIMIT 1").fetchone()
            if existing:
                response.status_code = status.HTTP_200_OK
                return _room_public(conn, existing)
            name = body.name or "전사 피드"
            cur = conn.execute(
                """INSERT INTO rooms (type, name, topic, participant_ids, status, created_by, created_at, updated_at)
                   VALUES ('feed', ?, ?, '[]', 'open', ?, ?, ?)""",
                (name, body.topic, created_by, ts, ts),
            )
            return _room_public(conn, _get_room(conn, cur.lastrowid))

        if t == "dept":
            dept = (body.department or "").strip()
            if not dept:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="부서 단톡방은 department 값이 필요합니다.")
            existing = conn.execute(
                "SELECT * FROM rooms WHERE type = 'dept' AND department = ?", (dept,)
            ).fetchone()
            if existing:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"'{dept}' 단톡방이 이미 있습니다.")
            name = body.name or f"{dept} 단톡방"
            topic = body.topic or f"{dept} 부서 단톡방"
            cur = conn.execute(
                """INSERT INTO rooms (type, name, department, topic, participant_ids, status, created_by, created_at, updated_at)
                   VALUES ('dept', ?, ?, ?, '[]', 'open', ?, ?, ?)""",
                (name, dept, topic, created_by, ts, ts),
            )
            return _room_public(conn, _get_room(conn, cur.lastrowid))

        if t == "dm":
            if body.employee_id is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="1:1 방은 employee_id 가 필요합니다.")
            emp = _get_employee(conn, body.employee_id)
            if not emp:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="대화 상대 직원을 찾을 수 없습니다.")
            existing = conn.execute(
                "SELECT * FROM rooms WHERE type = 'dm' AND employee_id = ?", (emp["id"],)
            ).fetchone()
            if existing:
                response.status_code = status.HTTP_200_OK
                return _room_public(conn, existing)
            name = body.name or f"{config.CEO_NAME} ↔ {emp['name']}"
            topic = body.topic or "대표와 1:1 대화"
            cur = conn.execute(
                """INSERT INTO rooms (type, name, employee_id, topic, participant_ids, status, created_by, created_at, updated_at)
                   VALUES ('dm', ?, ?, ?, ?, 'open', ?, ?, ?)""",
                (name, emp["id"], topic, json.dumps([emp["id"]]), created_by, ts, ts),
            )
            return _room_public(conn, _get_room(conn, cur.lastrowid))

        # meeting
        name = (body.name or body.topic or "").strip()
        if not name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="회의실은 회의 이름(name) 또는 안건(topic)이 필요합니다."
            )
        participant_ids = list(dict.fromkeys(int(x) for x in body.participant_ids))
        for pid in participant_ids:
            if not _get_employee(conn, pid):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"회의 참석 직원 ID {pid} 를 찾을 수 없습니다.")
        cur = conn.execute(
            """INSERT INTO rooms (type, name, topic, participant_ids, status, created_by, created_at, updated_at)
               VALUES ('meeting', ?, ?, ?, 'open', ?, ?, ?)""",
            (
                name,
                body.topic or name,
                json.dumps(participant_ids),
                created_by,
                ts,
                ts,
            ),
        )
        return _room_public(conn, _get_room(conn, cur.lastrowid))


@app.get("/api/rooms/{room_id}")
def get_room(room_id: int, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = _get_room(conn, room_id)
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="채팅방을 찾을 수 없습니다.")
        return _room_public(conn, row)


@app.patch("/api/rooms/{room_id}")
def update_room(room_id: int, body: RoomUpdate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = _get_room(conn, room_id)
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="채팅방을 찾을 수 없습니다.")
        fields: dict[str, Any] = body.model_dump(exclude_unset=True)
        if not fields:
            return _room_public(conn, row)
        if "participant_ids" in fields and fields["participant_ids"] is not None:
            ids = list(dict.fromkeys(int(x) for x in fields["participant_ids"]))
            for pid in ids:
                if not _get_employee(conn, pid):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST, detail=f"참석 직원 ID {pid} 를 찾을 수 없습니다."
                    )
            fields["participant_ids"] = json.dumps(ids)
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE rooms SET {cols} WHERE id = ?", [*fields.values(), room_id])
        return _room_public(conn, _get_room(conn, room_id))


# ---------------------------------------------------------------------------
# 메시지 & 릴레이 대기열
# ---------------------------------------------------------------------------


@app.post("/api/messages", status_code=status.HTTP_201_CREATED)
def send_message(body: MessageCreate, background_tasks: BackgroundTasks, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        room = _get_room(conn, body.room_id)
        if not room:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="채팅방을 찾을 수 없습니다.")
        if room["status"] == "closed":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="종료된 방에는 메시지를 보낼 수 없습니다.")

        # 발신자 결정
        if auth.kind == "ceo":
            sender_type = "ceo"
            sender_id = None
            sender_name = f"{config.CEO_NAME} 대표"
        else:
            if body.sender_id is not None:
                emp = _get_employee(conn, body.sender_id)
                if not emp:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="발신 직원을 찾을 수 없습니다.")
                if emp["status"] != "active":
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="비활성화된 직원은 메시지를 보낼 수 없습니다.")
                sender_type = body.sender_type or "employee"
                sender_id = emp["id"]
                sender_name = body.sender_name or emp["name"]
            else:
                sender_type = body.sender_type or "manager"
                sender_id = None
                sender_name = body.sender_name or (
                    config.MANAGER_NAME if sender_type == "manager" else "시스템" if sender_type == "system" else "직원 AI"
                )
        if sender_type == "system" and auth.kind == "ceo":
            sender_type = "ceo"

        if body.parent_id is not None:
            parent = conn.execute("SELECT id, room_id FROM messages WHERE id = ?", (body.parent_id,)).fetchone()
            if not parent or parent["room_id"] != body.room_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="답장 대상(parent_id)이 같은 방에 존재하지 않습니다."
                )

        # 멘션 / 수신자 해석
        mention_ids: set[int] = set()
        mention_all = False
        text_ids, text_all = _resolve_mention_tokens(conn, body.content)
        mention_ids |= text_ids
        mention_all = mention_all or text_all

        if body.mentions:
            employees = conn.execute("SELECT id, name FROM employees").fetchall()
            by_name = {e["name"]: e["id"] for e in employees}
            for m in body.mentions:
                if isinstance(m, int):
                    mention_ids.add(m)
                else:
                    token = str(m).strip().lstrip("@")
                    if token in MENTION_ALL_WORDS:
                        mention_all = True
                    elif token.isdigit():
                        mention_ids.add(int(token))
                    elif token in by_name:
                        mention_ids.add(by_name[token])
                    else:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST, detail=f"알 수 없는 멘션 대상입니다: '{m}'"
                        )
        recipient_ids = set(int(x) for x in (body.recipient_ids or []))

        targets = _resolve_targets(
            conn, room, sender_type, sender_id, mention_ids, recipient_ids, mention_all, sender_name
        )

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO messages (room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.room_id,
                sender_type,
                sender_id,
                sender_name,
                body.content,
                json.dumps(sorted(mention_ids)),
                body.parent_id,
                ts,
            ),
        )
        message_id = cur.lastrowid

        queued_for = []
        for emp_id in targets:
            emp = _get_employee(conn, emp_id)
            qcur = conn.execute(
                """INSERT INTO relay_queue (message_id, room_id, employee_id, status, created_at)
                   VALUES (?, ?, ?, 'pending', ?)""",
                (message_id, body.room_id, emp_id, ts),
            )
            queued_for.append({"queue_id": qcur.lastrowid, "employee_id": emp_id, "employee_name": emp["name"]})
        conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (ts, body.room_id))

        msg_row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        message = _message_public(conn, msg_row)

    # 대표/총괄 매니저가 보낸 메시지에만 직원 자동 답장을 백그라운드로 예약한다.
    # (직원 메시지에는 답장하지 않아 무한 루프를 막고, GEMINI_API_KEY 가 없으면 아무 동작도 하지 않는다)
    if (
        queued_for
        and sender_type in ("ceo", "manager")
        and gemini_bot.is_enabled()
    ):
        background_tasks.add_task(
            gemini_bot.process_message,
            message_id,
            body.room_id,
            queued_for,
            sorted(mention_ids),
            mention_all,
        )

    return {
        "message": message,
        "queued_for": queued_for,
        "mention_ids": sorted(mention_ids),
        "mention_all": mention_all,
    }


@app.get("/api/rooms/{room_id}/messages")
def list_messages(
    room_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    after_id: int | None = Query(default=None, ge=0),
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        room = _get_room(conn, room_id)
        if not room:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="채팅방을 찾을 수 없습니다.")
        if after_id is not None:
            rows = conn.execute(
                "SELECT * FROM messages WHERE room_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (room_id, after_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM (SELECT * FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT ?) AS recent ORDER BY id ASC",
                (room_id, limit),
            ).fetchall()
        messages = [_message_public(conn, r) for r in rows]
    return {"room_id": room_id, "count": len(messages), "messages": messages}


@app.get("/api/relay/pending")
def relay_pending(
    employee_id: int = Query(...),
    room_id: int | None = Query(default=None),
    queue_status: Literal["pending", "replied", "cancelled", "all"] = Query(default="pending", alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        emp = _get_employee(conn, employee_id)
        if not emp:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        sql = PENDING_SELECT + " WHERE q.employee_id = ?"
        params: list[Any] = [employee_id]
        if queue_status != "all":
            sql += " AND q.status = ?"
            params.append(queue_status)
        if room_id is not None:
            sql += " AND q.room_id = ?"
            params.append(room_id)
        sql += " ORDER BY q.id ASC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        pending = [_queue_public(r) for r in rows]
        return {
            "employee": {
                "id": emp["id"],
                "name": emp["name"],
                "role": emp["role"],
                "department": emp["department"],
                "status": emp["status"],
            },
            "count": len(pending),
            "pending": pending,
        }


@app.post("/api/relay/reply", status_code=status.HTTP_201_CREATED)
def relay_reply(body: ReplyCreate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        emp = _get_employee(conn, body.employee_id)
        if not emp:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        if emp["status"] != "active":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="비활성화된 직원은 답장할 수 없습니다.")

        if body.queue_id is not None:
            q = conn.execute("SELECT * FROM relay_queue WHERE id = ?", (body.queue_id,)).fetchone()
            if not q:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="대기열 항목을 찾을 수 없습니다.")
            if q["employee_id"] != body.employee_id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="다른 직원의 대기열 항목에는 답장할 수 없습니다.")
        elif body.message_id is not None:
            q = conn.execute(
                "SELECT * FROM relay_queue WHERE message_id = ? AND employee_id = ? ORDER BY id DESC LIMIT 1",
                (body.message_id, body.employee_id),
            ).fetchone()
            if not q:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="해당 메시지에 대한 대기열 항목이 없습니다."
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="queue_id 또는 message_id 중 하나는 반드시 보내야 합니다."
            )

        if q["status"] == "replied":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="이미 답장한 대기열 항목입니다.")
        if q["status"] == "cancelled":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="취소된 대기열 항목에는 답장할 수 없습니다.")

        original = conn.execute("SELECT * FROM messages WHERE id = ?", (q["message_id"],)).fetchone()
        if not original:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="원본 메시지를 찾을 수 없습니다.")

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO messages (room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (?, 'employee', ?, ?, ?, '[]', ?, ?)""",
            (q["room_id"], emp["id"], emp["name"], body.content, original["id"], ts),
        )
        reply_message_id = cur.lastrowid

        conn.execute(
            "UPDATE relay_queue SET status = 'replied', replied_at = ?, reply_message_id = ? WHERE id = ?",
            (ts, reply_message_id, q["id"]),
        )

        recipient_employee_id = original["sender_id"] if original["sender_type"] == "employee" else None
        icur = conn.execute(
            """INSERT INTO incoming_replies
               (employee_id, recipient_name, from_employee_id, from_name, room_id,
                source_message_id, reply_message_id, queue_id, content, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unread', ?)""",
            (
                recipient_employee_id,
                original["sender_name"],
                emp["id"],
                emp["name"],
                q["room_id"],
                original["id"],
                reply_message_id,
                q["id"],
                body.content,
                ts,
            ),
        )
        conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (ts, q["room_id"]))
        reply_row = conn.execute("SELECT * FROM messages WHERE id = ?", (reply_message_id,)).fetchone()
        queue_row = _find_pending_queue(conn, q["id"])
        room = _get_room(conn, q["room_id"])
        incoming_id = icur.lastrowid
        return {
            "reply_message": _message_public(conn, reply_row),
            "queue": _queue_public(queue_row),
            "incoming_reply_id": incoming_id,
            "delivered_to": {
                "employee_id": recipient_employee_id,
                "name": original["sender_name"],
            },
            "room": {"id": room["id"], "name": room["name"], "type": room["type"]},
        }


@app.get("/api/relay/incoming_replies")
def relay_incoming_replies(
    employee_id: int = Query(...),
    reply_status: Literal["unread", "acked", "all"] = Query(default="unread", alias="status"),
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        emp = _get_employee(conn, employee_id)
        if not emp:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")
        sql = """
            SELECT ir.*, r.name AS room_name, r.type AS room_type
            FROM incoming_replies ir
            LEFT JOIN rooms r ON r.id = ir.room_id
            WHERE ir.employee_id = ?
        """
        params: list[Any] = [employee_id]
        if reply_status != "all":
            sql += " AND ir.status = ?"
            params.append(reply_status)
        sql += " ORDER BY ir.id ASC"
        rows = conn.execute(sql, params).fetchall()
        replies = [_incoming_public(r) for r in rows]
    return {"employee_id": employee_id, "count": len(replies), "replies": replies}


@app.post("/api/relay/reply-ack")
def relay_reply_ack(body: ReplyAck, auth: AuthContext = Depends(require_auth)):
    ids: list[int] = []
    if body.reply_ids:
        ids.extend(int(x) for x in body.reply_ids)
    if body.reply_id is not None:
        ids.append(int(body.reply_id))
    ids = list(dict.fromkeys(ids))

    with db_session() as conn:
        if body.employee_id is not None and not _get_employee(conn, body.employee_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="직원을 찾을 수 없습니다.")

        if not ids and not body.ack_all:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="reply_ids / reply_id 를 보내거나 ack_all=true 로 전체 수신 확인하세요.",
            )

        if not ids:
            sql = "SELECT id, employee_id, status FROM incoming_replies WHERE status = 'unread'"
            params: list[Any] = []
            if body.employee_id is not None:
                sql += " AND employee_id = ?"
                params.append(body.employee_id)
            rows = conn.execute(sql, params).fetchall()
            ids = [r["id"] for r in rows]

        acked_ids: list[int] = []
        missing: list[int] = []
        forbidden: list[int] = []
        ts = now_iso()
        for rid in ids:
            row = conn.execute("SELECT id, employee_id, status FROM incoming_replies WHERE id = ?", (rid,)).fetchone()
            if not row:
                missing.append(rid)
                continue
            if body.employee_id is not None and row["employee_id"] != body.employee_id:
                forbidden.append(rid)
                continue
            if row["status"] == "acked":
                continue
            conn.execute(
                "UPDATE incoming_replies SET status = 'acked', acked_at = ? WHERE id = ?", (ts, rid)
            )
            acked_ids.append(rid)
    if forbidden and not acked_ids and not missing:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="다른 직원에게 온 답장은 수신 확인할 수 없습니다."
        )
    return {"acked": len(acked_ids), "acked_ids": acked_ids, "already_acked_or_skipped": len(ids) - len(acked_ids) - len(missing) - len(forbidden), "missing_ids": missing, "forbidden_ids": forbidden}


# ---------------------------------------------------------------------------
# 공유 지식
# ---------------------------------------------------------------------------


@app.get("/api/knowledge")
def list_knowledge(
    category: str | None = None,
    q: str | None = None,
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        sql = "SELECT * FROM knowledge WHERE 1=1"
        params: list[Any] = []
        if category:
            sql += " AND category = ?"
            params.append(category)
        if q:
            sql += " AND (title LIKE ? OR content LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like])
        sql += " ORDER BY updated_at DESC, id DESC"
        rows = conn.execute(sql, params).fetchall()
        items = rows_list(rows)
    return {"count": len(items), "items": items}


@app.get("/api/knowledge/{knowledge_id}")
def get_knowledge(knowledge_id: int, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="지식 문서를 찾을 수 없습니다.")
        return row_dict(row)


@app.post("/api/knowledge", status_code=status.HTTP_201_CREATED)
def create_knowledge(body: KnowledgeCreate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        ts = now_iso()
        author = body.author or auth.name
        cur = conn.execute(
            """INSERT INTO knowledge (category, title, content, author, version, created_at, updated_at, updated_by)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?)""",
            (body.category or "일반", body.title, body.content, author, ts, ts, author),
        )
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (cur.lastrowid,)).fetchone()
        return row_dict(row)


@app.put("/api/knowledge/{knowledge_id}")
@app.patch("/api/knowledge/{knowledge_id}")
def update_knowledge(knowledge_id: int, body: KnowledgeUpdate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="지식 문서를 찾을 수 없습니다.")
        fields: dict[str, Any] = body.model_dump(exclude_unset=True)
        if not fields:
            return row_dict(row)
        ts = now_iso()
        editor = fields.pop("author", None) or auth.name
        fields["updated_by"] = editor
        fields["version"] = row["version"] + 1
        fields["updated_at"] = ts
        cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE knowledge SET {cols} WHERE id = ?", [*fields.values(), knowledge_id])
        return row_dict(conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone())


@app.delete("/api/knowledge/{knowledge_id}")
def delete_knowledge(knowledge_id: int, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = conn.execute("SELECT id FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="지식 문서를 찾을 수 없습니다.")
        conn.execute("DELETE FROM knowledge WHERE id = ?", (knowledge_id,))
    return {"status": "ok", "deleted_id": knowledge_id}


# ---------------------------------------------------------------------------
# 전자결재
# ---------------------------------------------------------------------------


@app.get("/api/approvals")
def list_approvals(
    approval_status: Literal[
        "draft", "team_review", "lead_approved", "approved", "rejected", "hold", "conditional", "all"
    ] = Query(default="all", alias="status"),
    drafter_id: int | None = None,
    auth: AuthContext = Depends(require_auth),
):
    with db_session() as conn:
        sql = "SELECT * FROM approvals WHERE 1=1"
        params: list[Any] = []
        if approval_status != "all":
            sql += " AND status = ?"
            params.append(approval_status)
        if drafter_id is not None:
            sql += " AND drafter_id = ?"
            params.append(drafter_id)
        sql += " ORDER BY id DESC"
        rows = conn.execute(sql, params).fetchall()
        items = [_approval_public(conn, r) for r in rows]
        counts = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) AS c FROM approvals GROUP BY status").fetchall()
        }
    return {"count": len(items), "items": items, "status_counts": counts}


@app.post("/api/approvals", status_code=status.HTTP_201_CREATED)
def create_approval(body: ApprovalCreate, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        ts = now_iso()
        drafter_id = body.drafter_id
        drafter_name = body.drafter_name
        department = body.department
        if drafter_id is not None:
            emp = _get_employee(conn, drafter_id)
            if not emp:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="기안 직원을 찾을 수 없습니다.")
            drafter_name = drafter_name or emp["name"]
            department = department or emp["department"]
        if not drafter_name:
            drafter_name = auth.name if auth.kind == "ceo" else "직원 AI"

        cur = conn.execute(
            """INSERT INTO approvals
               (title, content, category, drafter_id, drafter_name, department, budget, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)""",
            (
                body.title,
                body.content,
                body.category or "일반",
                drafter_id,
                drafter_name,
                department,
                body.budget,
                ts,
                ts,
            ),
        )
        approval_id = cur.lastrowid
        conn.execute(
            """INSERT INTO approval_history (approval_id, from_status, to_status, action, actor, comment, created_at)
               VALUES (?, NULL, 'draft', 'create', ?, ?, ?)""",
            (approval_id, drafter_name, "기안 작성", ts),
        )
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return _approval_public(conn, row, include_history=True)


@app.get("/api/approvals/{approval_id}")
def get_approval(approval_id: int, auth: AuthContext = Depends(require_auth)):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="결재 문서를 찾을 수 없습니다.")
        return _approval_public(conn, row, include_history=True)


@app.post("/api/approvals/{approval_id}/action")
def approval_action(approval_id: int, body: ApprovalAction, auth: AuthContext = Depends(require_auth)):
    action = ACTION_ALIASES.get(body.action, body.action)
    comment = (body.comment or "").strip()

    # 대표 최종 결정은 대표(CEO) 로그인 토큰만 가능
    if action in FINAL_ACTIONS and auth.kind != "ceo":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="최종 결정(승인/반려/보류/조건부 승인)은 대표님 로그인 토큰으로만 수행할 수 있습니다.",
        )

    if action in COMMENT_REQUIRED_ACTIONS and not comment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"'{APPROVAL_STATUS_LABELS[action]}' 처리에는 결재 의견(comment)이 필요합니다.",
        )

    with db_session() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="결재 문서를 찾을 수 없습니다.")
        current = row["status"]
        allowed = APPROVAL_TRANSITIONS.get(current, set())
        if action not in allowed:
            allowed_labels = ", ".join(APPROVAL_STATUS_LABELS[s] for s in sorted(allowed)) or "없음(최종 완료)"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"현재 상태 '{APPROVAL_STATUS_LABELS[current]}' 에서는 '{body.action}' 처리를 할 수 없습니다. "
                    f"가능한 다음 단계: {allowed_labels}"
                ),
            )

        if auth.kind == "ceo":
            actor = f"{config.CEO_NAME} 대표"
        else:
            actor = body.actor_name or "직원 AI"

        ts = now_iso()
        updates: dict[str, Any] = {"status": action, "updated_at": ts}
        if action in FINAL_ACTIONS:
            updates["decision_comment"] = comment or None
            updates["decided_by"] = actor
            updates["decided_at"] = ts
        elif action == "team_review" and current in {"hold"}:
            # 보류 후 재상정: 이전 결정 기록 초기화
            updates["decision_comment"] = None
            updates["decided_by"] = None
            updates["decided_at"] = None

        cols = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(f"UPDATE approvals SET {cols} WHERE id = ?", [*updates.values(), approval_id])
        conn.execute(
            """INSERT INTO approval_history (approval_id, from_status, to_status, action, actor, comment, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (approval_id, current, action, body.action, actor, comment, ts),
        )
        updated = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return _approval_public(conn, updated, include_history=True)


# ---------------------------------------------------------------------------
# 실행 진입점 (uvicorn main:app)
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
