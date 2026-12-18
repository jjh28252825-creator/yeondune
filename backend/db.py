"""연두네 중계 서버 SQLite 저장소.

- 표준 라이브러리 sqlite3 만 사용한다.
- 연결은 요청마다 열고 닫으며, WAL 모드 + 짧은 트랜잭션으로 동시 접근을 처리한다.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

import config

_init_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '미배정',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','inactive')),
    emoji TEXT NOT NULL DEFAULT '🙂',
    color TEXT NOT NULL DEFAULT '#8BC34A',
    is_manager INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK(type IN ('feed','dept','dm','meeting')),
    name TEXT NOT NULL,
    department TEXT,
    employee_id INTEGER REFERENCES employees(id),
    topic TEXT NOT NULL DEFAULT '',
    participant_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed')),
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK(sender_type IN ('ceo','employee','manager','system')),
    sender_id INTEGER,
    sender_name TEXT NOT NULL,
    content TEXT NOT NULL,
    mentions TEXT NOT NULL DEFAULT '[]',
    parent_id INTEGER REFERENCES messages(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);

CREATE TABLE IF NOT EXISTS relay_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','replied','cancelled')),
    created_at TEXT NOT NULL,
    replied_at TEXT,
    reply_message_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_relay_queue_emp ON relay_queue(employee_id, status);

CREATE TABLE IF NOT EXISTS incoming_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER,
    recipient_name TEXT NOT NULL,
    from_employee_id INTEGER NOT NULL,
    from_name TEXT NOT NULL,
    room_id INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    reply_message_id INTEGER NOT NULL,
    queue_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unread' CHECK(status IN ('unread','acked')),
    created_at TEXT NOT NULL,
    acked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_incoming_emp ON incoming_replies(employee_id, status);

CREATE TABLE IF NOT EXISTS knowledge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL DEFAULT '일반',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '일반',
    drafter_id INTEGER,
    drafter_name TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '',
    budget INTEGER,
    status TEXT NOT NULL DEFAULT 'draft',
    decision_comment TEXT,
    decided_by TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approval_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id INTEGER NOT NULL REFERENCES approvals(id) ON DELETE CASCADE,
    from_status TEXT,
    to_status TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    revoked_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    """UTC ISO-8601 타임스탬프 (예: 2026-12-18T13:00:00Z)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def connect() -> sqlite3.Connection:
    path = config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(force_reset: bool = False) -> None:
    """테이블 생성 + 최초 1회 시드 데이터 주입."""
    with _init_lock:
        if force_reset:
            path = config.db_path()
            for suffix in ("", "-wal", "-shm"):
                try:
                    (path.parent / (path.name + suffix)).unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
        with db_session() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            seeded = conn.execute("SELECT value FROM meta WHERE key = 'seeded'").fetchone()
            if not seeded:
                seed_data(conn)
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('seeded', '1')")


def seed_data(conn: sqlite3.Connection) -> None:
    ts = now_iso()

    employees = [
        (
            "연두기획",
            "기획·블로그 담당",
            "기획팀",
            "블로그 주제 발굴, 포스팅 기획, 키워드 정리와 원고 초안을 담당합니다.",
            "active",
            "📝",
            "#8BC34A",
        ),
        (
            "연두스튜디오",
            "숏폼·영상 담당",
            "제작팀",
            "숏폼 기획·편집, 영상 스크립트, 업로드용 소재와 썸네일을 담당합니다.",
            "active",
            "🎬",
            "#FFB300",
        ),
        (
            "연두커머스",
            "커머스·리서치 담당",
            "커머스팀",
            "상품 리서치, 쇼핑 커넥트 소재 조사, 시장 트렌드 분석을 담당합니다.",
            "active",
            "🛒",
            "#4FC3F7",
        ),
    ]
    for name, role, dept, desc, status, emoji, color in employees:
        conn.execute(
            """INSERT OR IGNORE INTO employees
               (name, role, department, description, status, emoji, color, is_manager, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
            (name, role, dept, desc, status, emoji, color, ts, ts),
        )

    emp_rows = conn.execute("SELECT id, name, department FROM employees ORDER BY id").fetchall()
    emp_by_name = {r["name"]: r for r in emp_rows}

    # 전체 피드
    conn.execute(
        """INSERT INTO rooms (type, name, topic, participant_ids, status, created_by, created_at, updated_at)
           VALUES ('feed', '전사 피드', '전 직원이 함께 보는 공지·공유 피드', '[]', 'open', '시스템', ?, ?)""",
        (ts, ts),
    )

    # 부서별 단톡방
    for dept in ("기획팀", "제작팀", "커머스팀"):
        if any(r["department"] == dept for r in emp_rows):
            conn.execute(
                """INSERT INTO rooms (type, name, department, topic, participant_ids, status, created_by, created_at, updated_at)
                   VALUES ('dept', ?, ?, ? || ' 부서 단톡방', '[]', 'open', '시스템', ?, ?)""",
                (f"{dept} 단톡방", dept, dept, ts, ts),
            )

    # 대표 ↔ 직원 1:1 방
    for emp in emp_rows:
        conn.execute(
            """INSERT INTO rooms (type, name, employee_id, topic, participant_ids, status, created_by, created_at, updated_at)
               VALUES ('dm', ?, ?, '대표와 1:1 대화', ?, 'open', '시스템', ?, ?)""",
            (f"정호 ↔ {emp['name']}", emp["id"], json.dumps([emp["id"]], ensure_ascii=False), ts, ts),
        )

    # 공유 지식 초기 문서
    knowledge_seed = [
        (
            "운영 원칙",
            "연두네 운영 원칙 요약",
            "1. 대표(정호)는 최종 의사결정과 결재를 담당합니다.\n"
            "2. 총괄 매니저(햇살)는 업무를 분배하고 결과를 취합해 대표에게 보고합니다.\n"
            "3. 실무 직원은 대기열을 주기적으로 확인하고 반드시 답장합니다.\n"
            "4. 외부 발행·결제·계약·배포는 대표 승인(전자결재) 후에만 진행합니다.\n"
            "5. 규칙과 노하우는 이 공유 지식함에 버전을 올려 기록합니다.",
            "햇살 (총괄 매니저)",
        ),
        (
            "업무 가이드",
            "블로그 포스팅 기본 가이드",
            "- 제목: 핵심 키워드를 앞쪽에 배치하고 30자 이내로 작성\n"
            "- 도입부 3문장 안에 검색 의도를 명확히 제시\n"
            "- 소제목으로 3~5개 섹션 구성, 각 섹션은 300자 이상\n"
            "- 이미지/표 최소 1개, 출처 링크 표기\n"
            "- 발행 전 전자결재로 대표 승인을 받습니다.",
            "연두기획",
        ),
        (
            "업무 가이드",
            "대기열 확인·답장 체크리스트",
            "1. GET /api/relay/pending?employee_id=내ID 로 미응답 대기열을 확인합니다.\n"
            "2. 처리 결과를 POST /api/relay/reply 에 queue_id 와 함께 답장합니다.\n"
            "3. GET /api/relay/incoming_replies?employee_id=내ID 로 받은 답장을 확인합니다.\n"
            "4. 확인한 답장은 POST /api/relay/reply-ack 로 수신 처리합니다.",
            "햇살 (총괄 매니저)",
        ),
    ]
    for category, title, content, author in knowledge_seed:
        conn.execute(
            """INSERT INTO knowledge (category, title, content, author, version, created_at, updated_at, updated_by)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?)""",
            (category, title, content, author, ts, ts, author),
        )


def row_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_list(rows: list[sqlite3.Row]) -> list[dict]:
    return [row_dict(r) for r in rows]  # type: ignore[misc]
