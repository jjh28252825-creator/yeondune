"""DB 백엔드 호환 테스트 (기본 SQLite 실행에서 항상 동작).

- DATABASE_URL 정규화 / 백엔드 선택
- SQLite → PostgreSQL 방언 변환(placeholder, INSERT OR IGNORE/REPLACE, RETURNING, PRAGMA)
- PostgreSQL 스키마 파생
- PostgreSQL 연결 어댑터의 파라미터 변환·lastrowid 동작(가짜 커서)
- 기존(뮤즈 없는) DB → 뮤즈·1:1 방 업그레이드와 멱등성
"""

from __future__ import annotations

import os
import sqlite3

import config
import db


# ---------------------------------------------------------------------------
# DATABASE_URL / 백엔드 선택
# ---------------------------------------------------------------------------


def test_database_url_normalization(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert config.database_url() is None
    assert config.db_backend() == "sqlite"

    monkeypatch.setenv("DATABASE_URL", "  postgres://user:pw@ep-x.aws.neon.tech/neondb?sslmode=require ")
    assert config.database_url() == "postgresql://user:pw@ep-x.aws.neon.tech/neondb?sslmode=require"
    assert config.db_backend() == "postgresql"
    assert db.is_postgres() is True

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    assert config.database_url() == "postgresql://u:p@localhost/db"

    monkeypatch.setenv("DATABASE_URL", "mysql://u:p@localhost/db")
    assert config.database_url() is None
    assert config.db_backend() == "sqlite"

    monkeypatch.setenv("DATABASE_URL", "   ")
    assert config.database_url() is None


def test_suite_backend_matches_environment():
    # conftest 가 기본은 SQLite, YEONDUNE_TEST_PG_URL 이 있을 때만 PostgreSQL 로 실행한다.
    if os.environ.get("YEONDUNE_TEST_PG_URL"):
        assert db.is_postgres() is True
    else:
        assert db.is_postgres() is False


# ---------------------------------------------------------------------------
# SQL 방언 변환
# ---------------------------------------------------------------------------


def test_translate_placeholders_basic():
    sql, returns_id = db._translate_sql(
        "SELECT * FROM employees WHERE id = ? AND name = ?", escape_percent=True
    )
    assert sql == "SELECT * FROM employees WHERE id = %s AND name = %s"
    assert returns_id is False


def test_translate_placeholders_preserve_quoted_question_marks():
    sql, _ = db._translate_sql(
        "SELECT * FROM knowledge WHERE title LIKE '%?%' AND id = ?", escape_percent=True
    )
    assert sql == "SELECT * FROM knowledge WHERE title LIKE '%?%' AND id = %s"


def test_translate_escapes_percent_outside_literals():
    sql, _ = db._translate_sql(
        "SELECT id FROM t WHERE id % 2 = ? AND note = '100%'", escape_percent=True
    )
    assert sql == "SELECT id FROM t WHERE id %% 2 = %s AND note = '100%'"
    # 파라미터가 없으면(escape_percent=False) % 를 건드리지 않는다
    sql_no_params, _ = db._translate_sql("SELECT id FROM t WHERE id % 2 = 0")
    assert sql_no_params == "SELECT id FROM t WHERE id % 2 = 0"


def test_translate_insert_or_ignore_to_on_conflict_do_nothing():
    sql, returns_id = db._translate_sql(
        """INSERT OR IGNORE INTO employees
           (name, role, department, description, status, emoji, color, is_manager, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        escape_percent=True,
    )
    assert sql.startswith("INSERT INTO employees")
    assert "INSERT OR IGNORE" not in sql
    assert sql.endswith(" ON CONFLICT DO NOTHING RETURNING id")
    assert sql.count("%s") == 9
    assert returns_id is True


def test_translate_insert_or_replace_upserts():
    sql, rid = db._translate_sql(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", escape_percent=True
    )
    assert sql == (
        "INSERT INTO meta(key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
    )
    assert rid is False

    sql2, rid2 = db._translate_sql(
        "INSERT OR REPLACE INTO revoked_tokens (jti, expires_at, revoked_at) VALUES (?, ?, ?)",
        escape_percent=True,
    )
    assert sql2 == (
        "INSERT INTO revoked_tokens (jti, expires_at, revoked_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (jti) DO UPDATE SET expires_at = EXCLUDED.expires_at, revoked_at = EXCLUDED.revoked_at"
    )
    assert rid2 is False


def test_translate_pragma_is_noop():
    assert db._translate_sql("PRAGMA journal_mode = WAL") == ("", False)
    assert db._translate_sql("PRAGMA foreign_keys = ON") == ("", False)
    assert db._translate_sql("PRAGMA busy_timeout = 15000") == ("", False)


def test_translate_insert_returns_id_only_for_id_tables():
    sql, rid = db._translate_sql(
        "INSERT INTO messages (room_id, content) VALUES (?, ?)", escape_percent=True
    )
    assert sql == "INSERT INTO messages (room_id, content) VALUES (%s, %s) RETURNING id"
    assert rid is True

    sql2, rid2 = db._translate_sql(
        "INSERT INTO rooms (type, name) VALUES (?, ?);", escape_percent=True
    )
    assert sql2 == "INSERT INTO rooms (type, name) VALUES (%s, %s) RETURNING id"
    assert rid2 is True

    sql3, rid3 = db._translate_sql("SELECT id FROM employees WHERE name = ?", escape_percent=True)
    assert "RETURNING" not in sql3 and rid3 is False


def test_pg_schema_derived_without_autoincrement():
    assert "AUTOINCREMENT" not in db.PG_SCHEMA
    assert db.PG_SCHEMA.count("GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY") == 8
    stmts = db._split_statements(db.PG_SCHEMA)
    tables = [s for s in stmts if s.upper().startswith("CREATE TABLE")]
    indexes = [s for s in stmts if s.upper().startswith("CREATE INDEX")]
    assert len(tables) == 10
    assert len(indexes) == 3
    assert all(";" not in s for s in stmts)
    # SQLite 스키마는 그대로 AUTOINCREMENT 유지
    assert db.SCHEMA.count("AUTOINCREMENT") == 8


# ---------------------------------------------------------------------------
# PostgreSQL 연결 어댑터 (가짜 raw 연결)
# ---------------------------------------------------------------------------


class _FakeRawCursor:
    def __init__(self, log):
        self._log = log
        self._row = None

    def execute(self, sql, params=None):
        self._log.append((sql, params))
        if "RETURNING id" in sql:
            self._row = {"id": 42}

    def fetchone(self):
        return self._row

    def fetchall(self):
        return []

    def fetchmany(self, size=None):
        return []

    def close(self):
        pass


class _FakeRawConn:
    def __init__(self):
        self.log = []
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return _FakeRawCursor(self.log)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_pg_connection_adapter_translates_and_sets_lastrowid():
    raw = _FakeRawConn()
    conn = db.PGConnection(raw)

    cur = conn.execute(
        "INSERT INTO messages (room_id, content) VALUES (?, ?)", (1, "안녕? 100% 테스트")
    )
    assert cur.lastrowid == 42
    assert raw.log[-1] == (
        "INSERT INTO messages (room_id, content) VALUES (%s, %s) RETURNING id",
        (1, "안녕? 100% 테스트"),
    )

    noop = conn.execute("PRAGMA journal_mode = WAL")
    assert noop.fetchone() is None
    assert noop.fetchall() == []
    assert len(raw.log) == 1  # PRAGMA 는 PostgreSQL 로 보내지 않는다

    conn.execute("SELECT * FROM employees WHERE id = ?", [3])
    assert raw.log[-1] == ("SELECT * FROM employees WHERE id = %s", [3])

    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", ("seeded", "1"))
    assert raw.log[-1][0].endswith("ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")

    conn.commit()
    assert raw.committed is True
    conn.rollback()
    assert raw.rolled_back is True
    conn.close()
    assert raw.closed is True


# ---------------------------------------------------------------------------
# 기존 DB 업그레이드 → 5단계 공정 파이프라인 5인 조직 (기존 ID·대화 기록 보존)
# ---------------------------------------------------------------------------


def _make_legacy_db(path, *, with_muse: bool = False, with_history: bool = False) -> None:
    """개편 전 버전의 시드 DB(직원 3명 또는 4명, 부서방 3개, 1:1 방, seeded=1)를 만든다."""
    ts = db.now_iso()
    conn = sqlite3.connect(str(path))
    conn.executescript(db.SCHEMA)
    conn.execute("INSERT INTO meta(key, value) VALUES ('seeded', '1')")
    legacy_emps = [
        (1, "연두기획", "기획·블로그 담당", "기획팀"),
        (2, "연두스튜디오", "숏폼·영상 담당", "제작팀"),
        (3, "연두커머스", "커머스·리서치 담당", "커머스팀"),
    ]
    if with_muse:
        legacy_emps.append((4, "뮤즈", "블로그 작성 전담", "기획팀"))
    for eid, name, role, dept in legacy_emps:
        conn.execute(
            """INSERT INTO employees
               (id, name, role, department, description, status, emoji, color, is_manager, created_at, updated_at)
               VALUES (?, ?, ?, ?, '', 'active', '🙂', '#8BC34A', 0, ?, ?)""",
            (eid, name, role, dept, ts, ts),
        )
    conn.execute(
        """INSERT INTO rooms (id, type, name, topic, participant_ids, status, created_by, created_at, updated_at)
           VALUES (1, 'feed', '전사 피드', '전 직원이 함께 보는 공지·공유 피드', '[]', 'open', '시스템', ?, ?)""",
        (ts, ts),
    )
    for rid, dept in ((2, "기획팀"), (3, "제작팀"), (4, "커머스팀")):
        conn.execute(
            """INSERT INTO rooms (id, type, name, department, topic, participant_ids, status, created_by, created_at, updated_at)
               VALUES (?, 'dept', ?, ?, ?, '[]', 'open', '시스템', ?, ?)""",
            (rid, f"{dept} 단톡방", dept, f"{dept} 부서 단톡방", ts, ts),
        )
    for eid, name, _role, _dept in legacy_emps:
        conn.execute(
            """INSERT INTO rooms (id, type, name, employee_id, topic, participant_ids, status, created_by, created_at, updated_at)
               VALUES (?, 'dm', ?, ?, '대표와 1:1 대화', ?, 'open', '시스템', ?, ?)""",
            (4 + eid, f"정호 ↔ {name}", eid, f"[{eid}]", ts, ts),
        )
    conn.execute(
        """INSERT INTO knowledge (category, title, content, author, version, created_at, updated_at, updated_by)
           VALUES ('일반', '기존 문서', '내용', '연두기획', 1, ?, ?, '연두기획')""",
        (ts, ts),
    )
    if with_history:
        # 전사 피드 기존 대화(대표 질문 + 직원 1 답장) 와 대기열(미처리 1건 + 처리 완료 1건)
        conn.execute(
            """INSERT INTO messages (id, room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (1, 1, 'ceo', NULL, '정호 대표', '뮤즈한테 일 시킬수 있어?', '[]', NULL, ?)""",
            (ts,),
        )
        conn.execute(
            """INSERT INTO messages (id, room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (2, 1, 'employee', 1, '연두기획', '블로그 주제 발굴 업무를 맡고 있습니다.', '[]', 1, ?)""",
            (ts,),
        )
        conn.execute(
            """INSERT INTO relay_queue (id, message_id, room_id, employee_id, status, created_at)
               VALUES (1, 1, 1, 1, 'pending', ?)""",
            (ts,),
        )
        conn.execute(
            """INSERT INTO relay_queue (id, message_id, room_id, employee_id, status, created_at)
               VALUES (2, 1, 1, 4, 'replied', ?)""",
            (ts,),
        )
        # 1:1 방(정호 ↔ 뮤즈) 대화 2건
        conn.execute(
            """INSERT INTO messages (id, room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (3, 8, 'manager', NULL, '햇살', '뮤즈님 안녕하세요!', '[]', NULL, ?)""",
            (ts,),
        )
        conn.execute(
            """INSERT INTO messages (id, room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (4, 8, 'employee', 4, '뮤즈', '블로그 작성 전담 뮤즈입니다.', '[]', 3, ?)""",
            (ts,),
        )
        # 레거시 부서방(기획팀, id 2)에 대화 기록이 남아 있는 경우
        conn.execute(
            """INSERT INTO messages (id, room_id, sender_type, sender_id, sender_name, content, mentions, parent_id, created_at)
               VALUES (5, 2, 'ceo', NULL, '정호 대표', '기획팀 주간 목표 공유해 주세요', '[]', NULL, ?)""",
            (ts,),
        )
    conn.commit()
    conn.close()


def test_init_db_upgrades_legacy_three_employee_database(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_file = tmp_path / "legacy.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    _make_legacy_db(db_file)

    db.init_db()  # 개편
    db.init_db()  # 멱등성 — 두 번 실행해도 중복 없음

    with db.db_session() as conn:
        emps = conn.execute(
            "SELECT id, name, role, department, status, emoji, color, is_manager FROM employees ORDER BY id"
        ).fetchall()
        rooms = conn.execute(
            "SELECT id, type, name, department, employee_id, participant_ids, status FROM rooms ORDER BY id"
        ).fetchall()
        knowledge = conn.execute("SELECT COUNT(*) AS c FROM knowledge").fetchone()
        org_flag = conn.execute("SELECT value FROM meta WHERE key = 'org_v2'").fetchone()

    assert [e["id"] for e in emps] == [1, 2, 3, 4, 5]
    assert [e["name"] for e in emps] == ["제미나이", "뮤즈 1", "뮤즈 2", "햇살", "와플"]
    assert [e["role"] for e in emps] == [
        "1단계 · 리서치",
        "2단계 · 대본·원고 작성",
        "3단계 · 사진 제작",
        "4단계 · 영상 제작 · 총괄 매니저",
        "5단계 · 업로드 틀 완성",
    ]
    assert all(e["department"] == "제작 파이프라인" for e in emps)
    assert all(e["status"] == "active" for e in emps)
    assert [e["is_manager"] for e in emps] == [0, 0, 0, 1, 0]
    assert [e["emoji"] for e in emps] == ["🔎", "✍️", "🎨", "🌟", "🧇"]
    assert [e["color"] for e in emps] == ["#4FC3F7", "#AB47BC", "#FFB300", "#8BC34A", "#FF7043"]

    types = [r["type"] for r in rooms]
    assert types.count("feed") == 1 and types.count("dept") == 1 and types.count("dm") == 5
    dept = next(r for r in rooms if r["type"] == "dept")
    assert dept["name"] == "제작 파이프라인 단톡방"
    assert dept["department"] == "제작 파이프라인"
    # 메시지가 없던 레거시 부서방(기획팀·제작팀·커머스팀)은 정리(삭제)됐다
    assert [r["department"] for r in rooms if r["type"] == "dept"] == ["제작 파이프라인"]

    dm_by_emp = {r["employee_id"]: r for r in rooms if r["type"] == "dm"}
    assert [dm_by_emp[eid]["name"] for eid in (1, 2, 3, 4, 5)] == [
        "정호 ↔ 제미나이",
        "정호 ↔ 뮤즈 1",
        "정호 ↔ 뮤즈 2",
        "정호 ↔ 햇살",
        "정호 ↔ 와플",
    ]
    for eid in (1, 2, 3, 4, 5):
        assert dm_by_emp[eid]["participant_ids"] == f"[{eid}]"
        assert dm_by_emp[eid]["employee_id"] == eid
        assert dm_by_emp[eid]["status"] == "open"
    # 기존 공유 지식 문서는 그대로 보존된다
    assert knowledge["c"] == 1
    assert org_flag["value"] == "1"


def test_init_db_upgrade_keeps_history_cancels_stale_queue_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_file = tmp_path / "legacy4.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    _make_legacy_db(db_file, with_muse=True, with_history=True)

    db.init_db()
    db.init_db()  # 멱등성

    with db.db_session() as conn:
        emps = conn.execute("SELECT id, name, status, is_manager FROM employees ORDER BY id").fetchall()
        feed_msgs = conn.execute(
            "SELECT id, sender_type, sender_id, sender_name, content FROM messages WHERE room_id = 1 ORDER BY id"
        ).fetchall()
        dm8_msgs = conn.execute(
            "SELECT id, sender_type, sender_id, sender_name, content FROM messages WHERE room_id = 8 ORDER BY id"
        ).fetchall()
        queues = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM relay_queue").fetchall()}
        legacy_dept = conn.execute("SELECT id, status FROM rooms WHERE id = 2").fetchone()
        dm8 = conn.execute("SELECT name, employee_id FROM rooms WHERE id = 8").fetchone()

    # id 4(뮤즈) → 햇살, 신규 와플은 id 5 로 들어온다
    assert [e["id"] for e in emps] == [1, 2, 3, 4, 5]
    assert [e["name"] for e in emps] == ["제미나이", "뮤즈 1", "뮤즈 2", "햇살", "와플"]
    assert all(e["status"] == "active" for e in emps)
    assert [e["is_manager"] for e in emps] == [0, 0, 0, 1, 0]

    # 전사 피드 기존 대화 2건은 그대로 남는다 (sender_id 1 → 제미나이)
    assert [(m["id"], m["sender_name"]) for m in feed_msgs] == [(1, "정호 대표"), (2, "연두기획")]
    assert feed_msgs[1]["sender_id"] == 1
    assert "블로그 주제 발굴" in feed_msgs[1]["content"]

    # 1:1 방 8 은 `정호 ↔ 햇살` 로 이름만 바뀌고 대화 2건이 보존된다
    assert dm8["name"] == "정호 ↔ 햇살" and dm8["employee_id"] == 4
    assert [(m["id"], m["sender_name"]) for m in dm8_msgs] == [(3, "햇살"), (4, "뮤즈")]
    assert dm8_msgs[1]["sender_id"] == 4

    # 개편 전 미처리(pending) 대기열은 취소, 처리 완료(replied)는 유지
    assert queues == {1: "cancelled", 2: "replied"}

    # 대화 기록이 있던 레거시 부서방(기획팀)은 삭제하지 않고 종료 처리해 보존한다
    assert legacy_dept["status"] == "closed"

    # 개편 후 새로 생긴 대기열은 init_db 를 다시 실행해도 취소되지 않는다 (멱등)
    with db.db_session() as conn:
        conn.execute(
            """INSERT INTO relay_queue (message_id, room_id, employee_id, status, created_at)
               VALUES (2, 1, 5, 'pending', ?)""",
            (db.now_iso(),),
        )
        new_id = conn.execute("SELECT MAX(id) AS m FROM relay_queue").fetchone()["m"]
    db.init_db()
    with db.db_session() as conn:
        row = conn.execute("SELECT status FROM relay_queue WHERE id = ?", (new_id,)).fetchone()
        room_count = conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"]
        emp_count = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
    assert row["status"] == "pending"
    assert emp_count == 5
    assert room_count == 1 + 1 + 5 + 1  # feed + 제작 파이프라인 dept + dm 5 + 종료된 레거시 기획팀 방 1
