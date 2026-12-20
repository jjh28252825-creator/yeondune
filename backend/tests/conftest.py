from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# main / config 를 import 하기 전에 테스트용 환경변수를 고정한다.
_TMP_DIR = tempfile.mkdtemp(prefix="yeondune-test-")
os.environ["CEO_PASSWORD"] = "test-ceo-password"
os.environ["API_KEY"] = "test-api-key"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["ALLOWED_ORIGINS"] = "*"
os.environ["SESSION_TTL_HOURS"] = "168"
os.environ["MAX_EMPLOYEES"] = "20"
os.environ.pop("DATA_DIR", None)

# Gemini 자동 답장은 테스트에서 기본 비활성화한다.
# (실제 GEMINI_API_KEY 가 환경에 새어 있어도 테스트가 외부 API 를 호출하지 않도록 차단)
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GEMINI_MODEL", None)
os.environ["GEMINI_AUTO_REPLY"] = "false"

# 기본은 SQLite 로 테스트한다. 운영용 DATABASE_URL 이 실수로 새어 들어와
# 실제 DB 를 초기화하지 않도록 항상 제거하고, PostgreSQL 검증은 전용 변수로만 켠다.
os.environ.pop("DATABASE_URL", None)
_PG_TEST_URL = os.environ.get("YEONDUNE_TEST_PG_URL")
if _PG_TEST_URL:
    # 예) YEONDUNE_TEST_PG_URL=postgresql://postgres@127.0.0.1:5432/postgres pytest
    #     → 전체 스위트를 실제 PostgreSQL 에서 실행(테스트마다 스키마 재생성).
    os.environ["DATABASE_URL"] = _PG_TEST_URL
    os.environ.pop("DB_PATH", None)
else:
    os.environ["DB_PATH"] = str(Path(_TMP_DIR) / "yeondune-test.db")

import db  # noqa: E402
import main as main_module  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

CEO_PASSWORD = "test-ceo-password"
API_KEY = "test-api-key"


@pytest.fixture()
def client():
    """매 테스트마다 깨끗한 DB(시드 포함)로 초기화된 TestClient. (SQLite 또는 YEONDUNE_TEST_PG_URL 의 PostgreSQL)"""
    db.init_db(force_reset=True)
    with TestClient(main_module.app) as c:
        yield c


@pytest.fixture()
def api_headers():
    return {"X-API-Key": API_KEY}


@pytest.fixture()
def ceo_headers(client):
    resp = client.post("/api/auth/login", json={"password": CEO_PASSWORD})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}
