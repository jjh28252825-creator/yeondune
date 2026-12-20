"""연두네 중계 서버 설정.

모든 값은 환경변수로 주입할 수 있으며, 함수 호출 시점에 읽어
테스트에서 환경변수를 바꿔 끼울 수 있도록 한다.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

COMPANY_NAME = "연두네"
COMPANY_BUSINESS = "블로그 · 쇼핑 커넥트 · 커머스"
CEO_NAME = "정호"
MANAGER_NAME = "햇살"

DEFAULT_CEO_PASSWORD = "yeondune-ceo"
DEFAULT_API_KEY = "yeondune-local-api-key"
# 무료 티어에서 가장 안정적으로 동작하는 경량 텍스트 모델 (2026-12-20 실측 HTTP 200, 약 1~2초)
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def ceo_password() -> str:
    return _env("CEO_PASSWORD", DEFAULT_CEO_PASSWORD) or DEFAULT_CEO_PASSWORD


def api_key() -> str:
    return _env("API_KEY", DEFAULT_API_KEY) or DEFAULT_API_KEY


def allowed_origins() -> list[str]:
    raw = _env("ALLOWED_ORIGINS", "*") or "*"
    if raw == "*":
        return ["*"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def session_ttl_hours() -> int:
    try:
        return max(1, int(_env("SESSION_TTL_HOURS", "168") or "168"))
    except ValueError:
        return 168


def session_ttl_seconds() -> int:
    return session_ttl_hours() * 3600


def max_employees() -> int:
    """추가 가능한 최대 직원 수. 0 이면 무제한. 기본 20명(10명 이상 확장 지원)."""
    try:
        return max(0, int(_env("MAX_EMPLOYEES", "20") or "20"))
    except ValueError:
        return 20


def _abs_path(value: str) -> Path:
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def data_dir() -> Path:
    return _abs_path(_env("DATA_DIR", str(BASE_DIR / "data")) or str(BASE_DIR / "data"))


def db_path() -> Path:
    """DB 파일 경로. DB_PATH 가 있으면 우선, 없으면 DATA_DIR/yeondune.db."""
    explicit = _env("DB_PATH")
    if explicit:
        return _abs_path(explicit)
    return data_dir() / "yeondune.db"


def database_url() -> str | None:
    """PostgreSQL 접속 URL (DATABASE_URL).

    - `postgres://` 로 시작하면 psycopg 가 인식하는 `postgresql://` 로 정규화한다.
    - `postgresql://` 가 아니거나 비어 있으면 None → 기존 로컬 SQLite 사용.
    - `?sslmode=require` 등 쿼리 옵션(SSL 설정)은 그대로 유지한다. (Neon 등 관리형 PG)
    """
    raw = _env("DATABASE_URL")
    if not raw:
        return None
    value = raw.strip()
    if value.lower().startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://") :]
    if not value.lower().startswith("postgresql://"):
        return None
    return value


def db_backend() -> str:
    """현재 사용할 DB 백엔드: 'postgresql' 또는 'sqlite'."""
    return "postgresql" if database_url() else "sqlite"


def gemini_api_key() -> str | None:
    """Gemini API 키. 비어 있으면 자동 답장 비활성화(기존 동작 유지)."""
    return _env("GEMINI_API_KEY")


def gemini_model() -> str:
    """사용할 Gemini 모델 ID. GEMINI_MODEL 환경변수로 덮어쓸 수 있다."""
    return _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL


def gemini_auto_reply() -> bool:
    """Gemini 자동 답장 온오프. 기본 true, 'false'/'0'/'off'/'no' 면 끈다."""
    raw = (_env("GEMINI_AUTO_REPLY", "true") or "true").lower()
    return raw not in {"0", "false", "no", "off"}


def secret_key() -> str:
    """세션 토큰 서명 키. SECRET_KEY 환경변수가 없으면 DATA_DIR/secret.key 에 1회 생성해 저장."""
    env_key = _env("SECRET_KEY")
    if env_key:
        return env_key
    key_file = data_dir() / "secret.key"
    try:
        if key_file.exists():
            existing = key_file.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        key_file.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        key_file.write_text(generated, encoding="utf-8")
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        # 파일시스템이 읽기 전용인 경우 프로세스 한정 임시 키 사용
        return secrets.token_hex(32)
