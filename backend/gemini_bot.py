"""연두네 직원 실시간 자동 답장 엔진 — Gemini REST API(generateContent) 직접 호출.

- 외부 SDK 없이 표준 라이브러리 `urllib.request` 만 사용한다 (Render 빌드 최소화).
- `GEMINI_API_KEY` 가 있고 `GEMINI_AUTO_REPLY` 가 켜져 있을 때만 동작한다.
  키가 없거나 `GEMINI_AUTO_REPLY=false` 면 아무 일도 하지 않는다(기존 동작 유지).
- `POST /api/messages` 가 `queued_for` 를 만든 뒤 백그라운드 태스크로 `process_message` 를 실행한다.
  응답은 즉시 반환되고, 1~3초 뒤 직원 메시지가 방에 올라온다.
- 안전장치
  * 직원(`employee`)이 보낸 메시지에는 절대 자동 답장하지 않는다(무한 루프 방지).
  * Gemini 자동 답장은 Gemini 페르소나 3명(제미나이·뮤즈 1·뮤즈 2)에게만 한다.
    실제 피클 비서가 운영하는 햇살·와플의 이름으로는 절대 대신 답장하지 않는다.
  * 전사 피드(`feed`)에서 멘션이 없으면 1단계 리서치(`제미나이`) 1명만 짧게 답장한다.
  * 부서 단톡방(`dept`)·회의실(`meeting`)은 최대 2명까지만 답장한다.
  * Gemini 오류(429·타임아웃·네트워크)는 경고 로그만 남기고 queue row 를 pending 으로 유지한다.
  * API 키 값은 로그·응답·예외 메시지 어디에도 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any

import config
from db import db_session, now_iso

logger = logging.getLogger("yeondune.gemini_bot")

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
REQUEST_TIMEOUT_SECONDS = 25
MAX_OUTPUT_TOKENS = 512
TEMPERATURE = 0.7

MAX_HISTORY_MESSAGES = 10
MAX_KNOWLEDGE_DOCS = 5
DEPT_MAX_REPLIERS = 2

# ── 5단계 공정 파이프라인 5인 조직 기준 Gemini 자동 답장 범위 ────────────────
# Gemini 자동 답장을 맡는 AI 직원 (5단계 공정 파이프라인 1~3단계)
GEMINI_EMPLOYEE_NAMES = ("제미나이", "뮤즈 1", "뮤즈 2")
# 실제 피클 비서가 직접 운영하는 직원 — Gemini 가 절대 이름을 빌려 답장하지 않는다
PICKLE_EMPLOYEE_NAMES = ("햇살", "와플")
# 전사 피드에서 멘션이 없을 때 기본으로 답장하는 Gemini 직원 (1단계 리서치)
FEED_DEFAULT_REPLIER_NAME = "제미나이"

PIPELINE_STAGES = (
    ("1단계 리서치", "제미나이"),
    ("2단계 대본·원고 작성", "뮤즈 1"),
    ("3단계 사진 제작", "뮤즈 2"),
    ("4단계 영상 제작 · 총괄 매니저", "햇살 (실제 피클 비서)"),
    ("5단계 업로드 틀 완성", "와플 (실제 피클 비서 · 부계정 @jeongho249)"),
)

# Gemini 페르소나 3명의 단계별 지침
PERSONA_GUIDES: dict[str, str] = {
    "제미나이": (
        "너는 1단계 리서치 담당이다. 최신 이슈, 가격 비교(핀둬둬·쿠팡 제품의 개당 가격 등), "
        "광주 맛집/직구 후보, 기사·주장의 팩트체크 근거를 조사해 표와 출처로 정리한다. "
        "근거가 약하거나 확인이 필요하면 지어내지 않고 확인 필요라고 말한다."
    ),
    "뮤즈 1": (
        "너는 2단계 대본·원고 작성 담당이다. 1단계 리서치 결과를 바탕으로 블로그 원고, "
        "쇼츠/클립 대본, 초반 1초 훅, 스레드 초안을 쓴다. 가격은 최신 기준으로 적고, "
        "과장 없이 짧고 바로 쓸 수 있는 문장으로 쓴다."
    ),
    "뮤즈 2": (
        "너는 3단계 사진 제작 담당이다. 폰카 리얼 스냅샷, 카드 이미지, 썸네일, 이모티콘 시안의 "
        "구도·구성 기획과 이미지 생성 프롬프트를 만든다. 사람 얼굴·번호판은 모자이크 처리 원칙을 지킨다."
    ),
}

MAX_HISTORY_MESSAGE_CHARS = 600
MAX_KNOWLEDGE_CHARS = 500

ALLOWED_SENDER_TYPES = ("ceo", "manager")

ROOM_TYPE_LABELS = {
    "feed": "전사 피드",
    "dept": "부서 단톡방",
    "dm": "1:1 대화",
    "meeting": "회의실",
}

_MENTION_ALL_RE = re.compile(r"@(전체|모두|all|everyone)", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[가-힣]{2,}|[A-Za-z0-9]{2,}")


class GeminiError(RuntimeError):
    """Gemini 호출 실패. 메시지에 API 키 값은 포함하지 않는다."""


# ---------------------------------------------------------------------------
# 설정 / 상태
# ---------------------------------------------------------------------------


def is_enabled() -> bool:
    """GEMINI_API_KEY 가 설정되어 있고 GEMINI_AUTO_REPLY 가 켜져 있을 때만 True."""
    return bool(config.gemini_api_key()) and config.gemini_auto_reply()


def is_gemini_employee(name: Any) -> bool:
    """Gemini 자동 답장을 맡을 수 있는 직원인지. 실제 피클 비서(햇살·와플)는 절대 제외."""
    value = str(name or "").strip()
    return value in GEMINI_EMPLOYEE_NAMES and value not in PICKLE_EMPLOYEE_NAMES


def get_status() -> dict[str, Any]:
    """안전한 상태 요약 (키 값은 절대 포함하지 않는다)."""
    return {
        "enabled": is_enabled(),
        "model": config.gemini_model(),
        "auto_reply": config.gemini_auto_reply(),
        "api_key_configured": bool(config.gemini_api_key()),
        "gemini_employees": list(GEMINI_EMPLOYEE_NAMES),
        "pickle_employees": list(PICKLE_EMPLOYEE_NAMES),
        "feed_default_replier": FEED_DEFAULT_REPLIER_NAME,
    }


# ---------------------------------------------------------------------------
# 대상 선택 규칙
# ---------------------------------------------------------------------------


def _parse_mentions(raw: Any) -> list[int]:
    if not raw:
        return []
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    ids: list[int] = []
    for item in value:
        if isinstance(item, int):
            ids.append(item)
        elif isinstance(item, str) and item.isdigit():
            ids.append(int(item))
    return ids


def select_reply_targets(
    conn: Any,
    room: Any,
    message: Any,
    queued_for: list[dict[str, Any]],
    *,
    mention_all: bool = False,
) -> list[int]:
    """이 메시지에 실제로 자동 답장할 직원 ID 목록을 고른다.

    - `ceo` / `manager` 가 보낸 메시지에만 답장한다. (`employee` → 무한 루프 방지로 제외)
    - `dm` → 해당 직원 1명 (Gemini 페르소나일 때만)
    - `dept` / `meeting` → 대상 직원 중 최대 2명 (Gemini 페르소나일 때만)
    - `feed` → 멘션이 없으면 1단계 직원(`제미나이`) 1명만, 멘션이 있으면 멘션된 직원들
    - 최종 후보는 Gemini 페르소나(제미나이·뮤즈 1·뮤즈 2)로만 추린다.
      실제 피클 비서(햇살·와플)는 그들 대기열만 받고, Gemini 가 이름을 빌려 답장하지 않는다.
    """
    if message["sender_type"] not in ALLOWED_SENDER_TYPES:
        return []

    candidate_ids: list[int] = []
    for q in queued_for or []:
        try:
            eid = int(q["employee_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if eid not in candidate_ids:
            candidate_ids.append(eid)
    if not candidate_ids:
        return []

    if not mention_all and _MENTION_ALL_RE.search(message["content"] or ""):
        mention_all = True
    mention_ids = set(_parse_mentions(message["mentions"]))
    room_type = room["type"]

    if room_type == "dm":
        chosen = candidate_ids[:1]
    elif room_type == "feed":
        if mention_all:
            chosen = candidate_ids
        elif mention_ids:
            chosen = [eid for eid in candidate_ids if eid in mention_ids]
        else:
            rep = conn.execute(
                "SELECT id FROM employees WHERE name = ? AND status = 'active'",
                (FEED_DEFAULT_REPLIER_NAME,),
            ).fetchone()
            if rep is not None and rep["id"] in candidate_ids:
                chosen = [rep["id"]]
            else:
                chosen = candidate_ids[:1]
    else:  # dept / meeting
        chosen = candidate_ids[:DEPT_MAX_REPLIERS]

    # Gemini 자동 답장은 Gemini 페르소나(제미나이·뮤즈 1·뮤즈 2)에게만.
    # 실제 피클 비서(햇살·와플)의 이름으로는 절대 대신 답장하지 않는다.
    eligible: list[int] = []
    for eid in sorted(set(chosen)):
        emp = conn.execute("SELECT name FROM employees WHERE id = ?", (eid,)).fetchone()
        if emp is not None and is_gemini_employee(emp["name"]):
            eligible.append(eid)
    return eligible


# ---------------------------------------------------------------------------
# 프롬프트 구성
# ---------------------------------------------------------------------------


def _truncate(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").lower()))


def select_relevant_knowledge(conn: Any, query: str, limit: int = MAX_KNOWLEDGE_DOCS) -> list[dict[str, Any]]:
    """질문 내용과 관련된 공유 지식을 최대 `limit` 건 고른다. (겹치는 게 없으면 최신순)"""
    rows = conn.execute(
        "SELECT * FROM knowledge ORDER BY updated_at DESC, id DESC LIMIT 50"
    ).fetchall()
    if not rows or limit <= 0:
        return []
    tokens = sorted(_tokenize(query))[:60]
    scored: list[tuple[int, int, Any]] = []
    for idx, row in enumerate(rows):
        title = (row["title"] or "").lower()
        content = (row["content"] or "").lower()
        score = 0
        for tok in tokens:
            if tok in title:
                score += 3
            if tok in content:
                score += 1
        # 점수 내림차순, 동점이면 최신순(idx 작은 것)
        scored.append((score, -idx, row))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    picked = [row for _, _, row in scored[:limit]]
    return [
        {
            "category": row["category"],
            "title": row["title"],
            "content": row["content"],
        }
        for row in picked
    ]


def build_system_prompt(employee: Any, room: Any, knowledge_items: list[dict[str, Any]]) -> str:
    role = (employee["role"] or "").strip()
    department = (employee["department"] or "").strip()
    description = (employee["description"] or "").strip() or role
    room_type = room["type"]
    room_label = ROOM_TYPE_LABELS.get(room_type, room_type)

    lines = [
        "너는 연두네 AI 회사의 직원이다. 아래 정체성과 규칙에 따라 방에 올라온 메시지에 답장한다.",
        "",
        "[직원 정보]",
        f"- 이름: {employee['name']}",
        f"- 역할: {role}",
        f"- 부서: {department}",
        f"- 담당 업무: {description}",
        "- 회사: 연두네 (네이버 블로그·클립, 유튜브 쇼츠, 인스타 릴스·스레드, 쇼핑 커넥트, LINE·OGQ 이모티콘)",
        f"- 대표: {config.CEO_NAME} / 총괄 매니저: {config.MANAGER_NAME}",
        "",
        "[5단계 공정 파이프라인 5인 조직]",
    ]
    for idx, (stage, who) in enumerate(PIPELINE_STAGES, start=1):
        marker = "  ← 나" if who.startswith(str(employee["name"]).strip()) else ""
        lines.append(f"{idx}. {stage}: {who}{marker}")
    lines.extend(
        [
            "- 공정 순서: 제미나이 → 뮤즈 1 → 뮤즈 2 → 햇살 → 와플. 나는 내 단계 산출물까지만 만들고, 다음 단계로 넘길 내용을 짧게 정리한다.",
            f"- {'·'.join(PICKLE_EMPLOYEE_NAMES)}은(는) 실제 피클 비서가 직접 운영한다. 내가 그들 이름으로 답하거나 대신 결정하지 않는다.",
            "- 최종 승인과 네이버 앱 발행은 대표가 직접 한다.",
        ]
    )
    guide = PERSONA_GUIDES.get(str(employee["name"]).strip())
    if guide:
        lines.extend(["", "[내 단계 지침]", guide])

    lines.extend(
        [
            "",
            "[채팅방 정보]",
            f"- 방 이름: {room['name']}",
            f"- 방 종류: {room_label} ({room_type})",
            f"- 방 주제: {(room['topic'] or '').strip() or '-'}",
            "",
            "[답장 규칙]",
            "1. 반드시 한국어 존댓말로 답한다.",
            "2. 짧고 실용적으로 2~5문장 이내로 답한다.",
            "3. 자신의 역할과 담당 업무 범위에 맞는 관점으로 답한다. 다른 직원 담당 업무는 그 직원에게 넘긴다.",
            "4. 대화 내용과 공유 지식에 없는 사실은 지어내지 않는다. 모르면 확인이 필요하다고 말한다.",
            "5. 외부 발행·결제·계약·배포는 대표 승인(전자결재) 후에만 진행한다는 운영 원칙을 지킨다.",
            "6. 인사말·서명·이모지 나열 없이 답장 본문만 출력한다.",
        ]
    )

    if knowledge_items:
        lines.append("")
        lines.append("[공유 지식 — 참고 자료]")
        for idx, item in enumerate(knowledge_items, start=1):
            lines.append(
                f"{idx}. ({item['category']}) {item['title']}: "
                f"{_truncate(item['content'], MAX_KNOWLEDGE_CHARS)}"
            )
    else:
        lines.append("")
        lines.append("[공유 지식 — 참고 자료]")
        lines.append("(등록된 공유 지식 없음)")
    return "\n".join(lines)


def build_user_prompt(message: Any, history: list[dict[str, Any]], employee: Any) -> str:
    lines: list[str] = ["[최근 대화] (오래된 순)"]
    if history:
        for item in history:
            sender = item.get("sender_name") or "알 수 없음"
            content = _truncate(item.get("content"), MAX_HISTORY_MESSAGE_CHARS)
            lines.append(f"{sender}: {content}")
    else:
        lines.append("(이전 대화 없음)")
    lines.extend(
        [
            "",
            "[답장할 메시지]",
            f"{message['sender_name']}: {_truncate(message['content'], MAX_HISTORY_MESSAGE_CHARS)}",
            "",
            f"위 메시지에 {employee['name']}({employee['role']}) 직원으로서 답장하세요.",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Gemini REST 호출
# ---------------------------------------------------------------------------


def _extract_error_message(body: bytes, limit: int = 200) -> str:
    text = ""
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        text = str(data.get("error", {}).get("message", "") or "")
    except (ValueError, AttributeError):
        text = body.decode("utf-8", errors="replace")
    return _truncate(text.replace("\n", " "), limit)


def call_gemini(
    system_instruction: str,
    user_prompt: str,
    *,
    model: str | None = None,
    api_key: str | None = None,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> str:
    """Gemini `generateContent` 1회 호출. 실패 시 `GeminiError` (키 값은 메시지에 없음)."""
    key = api_key or config.gemini_api_key()
    if not key:
        raise GeminiError("GEMINI_API_KEY 가 설정되어 있지 않습니다.")
    model_id = (model or config.gemini_model() or "").strip()
    if model_id.startswith("models/"):
        model_id = model_id[len("models/") :]
    if not model_id:
        raise GeminiError("GEMINI_MODEL 이 비어 있습니다.")

    url = GEMINI_ENDPOINT.format(model=model_id)
    payload = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": TEMPERATURE,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
        },
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # pragma: no cover - 본문 읽기 실패 방어
            body = b""
        detail = _extract_error_message(body)
        raise GeminiError(f"Gemini API HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        raise GeminiError(f"Gemini API 연결 실패: {_truncate(str(reason), 160)}") from None

    try:
        data = json.loads(raw)
    except ValueError:
        raise GeminiError("Gemini API 응답을 JSON 으로 해석하지 못했습니다.") from None

    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiError("Gemini API 응답에 후보가 없습니다.")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text", "")) for p in parts).strip()
    if not text:
        finish = candidates[0].get("finishReason") or "UNKNOWN"
        raise GeminiError(f"Gemini API 응답이 비어 있습니다. (finishReason={finish})")
    return text


# ---------------------------------------------------------------------------
# 백그라운드 처리
# ---------------------------------------------------------------------------


def _collect_jobs(
    message_id: int,
    room_id: int,
    queued_for: list[dict[str, Any]],
    mention_ids: list[int],
    mention_all: bool,
) -> list[dict[str, Any]]:
    """DB 에서 직원·방·최근 대화·공유 지식을 모아 작업 목록을 만든다. (짧은 DB 세션)"""
    with db_session() as conn:
        message = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if message is None or room is None:
            return []
        if message["sender_type"] not in ALLOWED_SENDER_TYPES:
            return []

        targets = select_reply_targets(
            conn, room, message, queued_for, mention_all=mention_all
        )
        if not targets:
            return []

        queue_by_emp: dict[int, int] = {}
        for q in queued_for or []:
            try:
                queue_by_emp[int(q["employee_id"])] = int(q["queue_id"])
            except (KeyError, TypeError, ValueError):
                continue

        hist_rows = conn.execute(
            "SELECT sender_name, sender_type, content FROM messages "
            "WHERE room_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
            (room_id, message_id, MAX_HISTORY_MESSAGES),
        ).fetchall()
        history = [dict(r) for r in reversed(hist_rows)]

        room_dict = dict(room)
        message_dict = dict(message)
        query = f"{message_dict.get('content', '')} {room_dict.get('topic', '')}"
        knowledge_items = select_relevant_knowledge(conn, query)

        jobs: list[dict[str, Any]] = []
        for emp_id in targets:
            emp = conn.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
            if emp is None or emp["status"] != "active":
                continue
            # 실제 피클 비서(햇살·와플)는 Gemini 가 절대 사칭하지 않는다
            if not is_gemini_employee(emp["name"]):
                continue
            queue_id = queue_by_emp.get(emp_id)
            if queue_id is None:
                continue
            # 이미 답장(replied)되었거나 취소된 대기열은 Gemini 호출을 아끼기 위해 건너뜄다
            qrow = conn.execute(
                "SELECT status FROM relay_queue WHERE id = ?", (queue_id,)
            ).fetchone()
            if qrow is None or qrow["status"] != "pending":
                continue
            jobs.append(
                {
                    "queue_id": queue_id,
                    "employee": dict(emp),
                    "room": room_dict,
                    "message": message_dict,
                    "history": history,
                    "knowledge": knowledge_items,
                }
            )
        return jobs


def _save_reply(job: dict[str, Any], content: str) -> int | None:
    """생성된 답장을 messages 에 저장하고 relay_queue 를 replied 로 갱신한다."""
    with db_session() as conn:
        q = conn.execute("SELECT * FROM relay_queue WHERE id = ?", (job["queue_id"],)).fetchone()
        if q is None or q["status"] != "pending":
            return None  # 이미 처리(다른 응답자)되었거나 취소됨
        emp = conn.execute("SELECT * FROM employees WHERE id = ?", (job["employee"]["id"],)).fetchone()
        if emp is None or emp["status"] != "active":
            return None
        original = conn.execute(
            "SELECT * FROM messages WHERE id = ?", (q["message_id"],)
        ).fetchone()
        if original is None:
            return None

        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO messages (room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (?, 'employee', ?, ?, ?, '[]', ?, ?)""",
            (q["room_id"], emp["id"], emp["name"], content, original["id"], ts),
        )
        reply_message_id = cur.lastrowid

        conn.execute(
            "UPDATE relay_queue SET status = 'replied', replied_at = ?, reply_message_id = ? "
            "WHERE id = ? AND status = 'pending'",
            (ts, reply_message_id, q["id"]),
        )

        recipient_employee_id = original["sender_id"] if original["sender_type"] == "employee" else None
        conn.execute(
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
                content,
                ts,
            ),
        )
        conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (ts, q["room_id"]))
        return reply_message_id


def process_message(
    message_id: int,
    room_id: int,
    queued_for: list[dict[str, Any]],
    mention_ids: list[int] | None = None,
    mention_all: bool = False,
) -> list[dict[str, Any]]:
    """백그라운드 태스크 진입점. 어떤 예외가 나도 서버를 죽이지 않는다."""
    if not is_enabled():
        return []

    try:
        jobs = _collect_jobs(message_id, room_id, queued_for, list(mention_ids or []), mention_all)
    except Exception as exc:  # pragma: no cover - DB 장애 방어
        logger.warning("Gemini 자동 답장 준비 실패 (message_id=%s): %s", message_id, exc)
        return []

    results: list[dict[str, Any]] = []
    for job in jobs:
        emp = job["employee"]
        try:
            system_prompt = build_system_prompt(emp, job["room"], job["knowledge"])
            user_prompt = build_user_prompt(job["message"], job["history"], emp)
            content = call_gemini(system_prompt, user_prompt).strip()
            if not content:
                logger.warning(
                    "Gemini 자동 답장 빈 응답 (employee_id=%s, queue_id=%s)",
                    emp["id"],
                    job["queue_id"],
                )
                continue
            reply_message_id = _save_reply(job, content)
            if reply_message_id is not None:
                results.append(
                    {
                        "employee_id": emp["id"],
                        "employee_name": emp["name"],
                        "queue_id": job["queue_id"],
                        "reply_message_id": reply_message_id,
                    }
                )
                logger.info(
                    "Gemini 자동 답장 완료 (employee=%s, queue_id=%s, message_id=%s)",
                    emp["name"],
                    job["queue_id"],
                    reply_message_id,
                )
        except GeminiError as exc:
            # 429/503/타임아웃/네트워크 오류 → 경고만 남기고 queue row 는 pending 유지
            logger.warning(
                "Gemini 자동 답장 실패 (employee_id=%s, queue_id=%s): %s",
                emp.get("id"),
                job.get("queue_id"),
                exc,
            )
        except Exception as exc:  # pragma: no cover - 예상치 못한 오류 방어
            logger.warning(
                "Gemini 자동 답장 처리 오류 (employee_id=%s, queue_id=%s): %s: %s",
                emp.get("id"),
                job.get("queue_id"),
                type(exc).__name__,
                exc,
            )
    return results
