"""연두네 직원 실시간 자동 답장 엔진 — Gemini REST API(generateContent) 직접 호출.

- 외부 SDK 없이 표준 라이브러리 `urllib.request` 만 사용한다 (Render 빌드 최소화).
- `GEMINI_API_KEY` 가 있고 `GEMINI_AUTO_REPLY` 가 켜져 있을 때만 동작한다.
  키가 없거나 `GEMINI_AUTO_REPLY=false` 면 아무 일도 하지 않는다(기존 동작 유지).
- `POST /api/messages` 가 `queued_for` 를 만든 뒤 백그라운드 태스크로 `process_message` 를 실행한다.
  응답은 즉시 반환되고, 1~3초 뒤 직원 메시지가 방에 올라온다.
- 안전장치
  * 직원(`employee`)이 보낸 메시지에는 절대 자동 답장하지 않는다(무한 루프 방지).
  * 전사 피드(`feed`)에서 멘션이 없으면 대표 직원 1명(`연두기획`)만 짧게 답장한다.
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
FEED_DEFAULT_REPLIER_NAME = "연두기획"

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


def get_status() -> dict[str, Any]:
    """안전한 상태 요약 (키 값은 절대 포함하지 않는다)."""
    return {
        "enabled": is_enabled(),
        "model": config.gemini_model(),
        "auto_reply": config.gemini_auto_reply(),
        "api_key_configured": bool(config.gemini_api_key()),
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
    - `dm` → 해당 직원 1명
    - `dept` / `meeting` → 대상 직원 중 최대 2명
    - `feed` → 멘션이 없으면 대표 직원(`연두기획`) 1명만, 멘션이 있으면 멘션된 직원들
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

    return sorted(set(chosen))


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
        "- 회사: 연두네 (블로그 · 쇼핑 커넥트 · 커머스)",
        f"- 대표: {config.CEO_NAME} / 총괄 매니저: {config.MANAGER_NAME}",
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
