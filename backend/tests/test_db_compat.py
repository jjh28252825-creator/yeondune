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
# 기존 DB 업그레이드 (뮤즈 추가, 기존 ID·방 구조 유지)
# ---------------------------------------------------------------------------


def _make_legacy_db(path) -> None:
    """뮤즈 추가 전 버전의 시드 DB(직원 3명 · 방 7개 · 지식 3개 · seeded=1)를 만든다."""
    ts = db.now_iso()
    conn = sqlite3.connect(str(path))
    conn.executescript(db.SCHEMA)
    conn.execute("INSERT INTO meta(key, value) VALUES ('seeded', '1')")
    legacy_emps = [
        (1, "연두기획", "기획·블로그 담당", "기획팀"),
        (2, "연두스튜디오", "숏폼·영상 담당", "제작팀"),
        (3, "연두커머스", "커머스·리서치 담당", "커머스팀"),
    ]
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
    for eid, name in ((1, "연두기획"), (2, "연두스튜디오"), (3, "연두커머스")):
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
    conn.commit()
    conn.close()


def test_init_db_upgrades_legacy_database_with_muse_once(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_file = tmp_path / "legacy.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    _make_legacy_db(db_file)

    db.init_db()  # 업그레이드
    db.init_db()  # 멱등성 — 두 번 실행해도 중복 없음

    with db.db_session() as conn:
        emps = conn.execute(
            "SELECT id, name, role, department, description, status, emoji, color, is_manager FROM employees ORDER BY id"
        ).fetchall()
        rooms = conn.execute("SELECT id, type, name, employee_id, participant_ids FROM rooms ORDER BY id").fetchall()
        knowledge = conn.execute("SELECT COUNT(*) AS c FROM knowledge").fetchone()

    assert [e["id"] for e in emps] == [1, 2, 3, 4]
    assert [e["name"] for e in emps] == ["연두기획", "연두스튜디오", "연두커머스", "뮤즈"]
    muse = emps[3]
    assert muse["role"] == "블로그 작성 전담"
    assert muse["department"] == "기획팀"
    assert muse["description"] == "블로그 원고 작성, SEO 키워드 배치, 제목·해시태그 다듬기를 담당합니다."
    assert muse["status"] == "active"
    assert muse["emoji"] == "✍️"
    assert muse["color"] == "#AB47BC"
    assert muse["is_manager"] == 0

    # 기존 방 7개 유지 + 뮤즈 1:1 방 1개 = 8개 (부서방은 중복 생성 안 함)
    assert len(rooms) == 8
    types = [r["type"] for r in rooms]
    assert types.count("feed") == 1 and types.count("dept") == 3 and types.count("dm") == 4
    muse_dm = [r for r in rooms if r["type"] == "dm" and r["employee_id"] == 4]
    assert len(muse_dm) == 1
    assert muse_dm[0]["name"] == "정호 ↔ 뮤즈"
    assert muse_dm[0]["participant_ids"] == "[4]"
    assert knowledge["c"] == 1
