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
os.environ["DB_PATH"] = str(Path(_TMP_DIR) / "yeondune-test.db")
os.environ["ALLOWED_ORIGINS"] = "*"
os.environ["SESSION_TTL_HOURS"] = "168"
os.environ["MAX_EMPLOYEES"] = "20"
os.environ.pop("DATA_DIR", None)

import db  # noqa: E402
import main as main_module  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

CEO_PASSWORD = "test-ceo-password"
API_KEY = "test-api-key"


@pytest.fixture()
def client():
    """매 테스트마다 깨끗한 SQLite DB(시드 포함)로 초기화된 TestClient."""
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
