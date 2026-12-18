"""연두네 인증 모듈.

- 대표 로그인: POST /api/auth/login 의 비밀번호(CEO_PASSWORD) 검증
  → HMAC-SHA256 서명 세션 토큰(만료 시간 포함) 발급.
- 직원 AI / 내부 API: X-API-Key 헤더(API_KEY) 인증.
- 세션 토큰은 DB의 revoked_tokens 로 로그아웃(무효화)을 지원한다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status

import config
from db import db_session, now_iso

# 로그인 실패 횟수 제한 (무차별 대입 완화)
_LOCK = threading.Lock()
_FAILURES: dict[str, list[float]] = {}
FAILURE_WINDOW_SECONDS = 300
MAX_FAILURES = 10
LOCKOUT_SECONDS = 300


@dataclass
class AuthContext:
    kind: str  # "ceo" | "api_key"
    name: str
    jti: str | None = None
    exp: int | None = None


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _sign(body: str) -> str:
    secret = config.secret_key().encode("utf-8")
    digest = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def create_session_token() -> tuple[str, dict[str, Any]]:
    now = int(time.time())
    exp = now + config.session_ttl_seconds()
    payload: dict[str, Any] = {
        "sub": "ceo",
        "name": config.CEO_NAME,
        "role": "ceo",
        "company": config.COMPANY_NAME,
        "iat": now,
        "exp": exp,
        "jti": secrets.token_hex(12),
    }
    body = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    token = f"{body}.{_sign(body)}"
    return token, payload


def verify_session_token(token: str) -> dict[str, Any]:
    if not token or token.count(".") != 1:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="세션 토큰 형식이 올바르지 않습니다.")
    body, sig = token.split(".", 1)
    expected = _sign(body)
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="세션 토큰 서명이 유효하지 않습니다.")
    try:
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="세션 토큰을 해석할 수 없습니다.")
    if not isinstance(payload, dict) or payload.get("role") != "ceo":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="세션 토큰 정보가 올바르지 않습니다.")
    exp = payload.get("exp", 0)
    if not isinstance(exp, (int, float)) or int(exp) < int(time.time()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="세션이 만료되었습니다. 다시 로그인해 주세요.")
    jti = payload.get("jti")
    if jti:
        with db_session() as conn:
            revoked = conn.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (jti,)).fetchone()
        if revoked:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="로그아웃된 세션입니다. 다시 로그인해 주세요.")
    return payload


def revoke_session_token(payload: dict[str, Any]) -> None:
    jti = payload.get("jti")
    if not jti:
        return
    exp = int(payload.get("exp", time.time()))
    with db_session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO revoked_tokens (jti, expires_at, revoked_at) VALUES (?, ?, ?)",
            (jti, exp, now_iso()),
        )
        # 만료된 무효화 기록 정리
        conn.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (int(time.time()),))


def check_login_throttle(client_key: str) -> None:
    now = time.time()
    with _LOCK:
        attempts = [t for t in _FAILURES.get(client_key, []) if now - t < FAILURE_WINDOW_SECONDS]
        _FAILURES[client_key] = attempts
        if len(attempts) >= MAX_FAILURES and now - attempts[-1] < LOCKOUT_SECONDS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.",
            )


def record_login_failure(client_key: str) -> None:
    with _LOCK:
        _FAILURES.setdefault(client_key, []).append(time.time())


def clear_login_failures(client_key: str) -> None:
    with _LOCK:
        _FAILURES.pop(client_key, None)


def verify_ceo_password(password: str) -> bool:
    expected = config.ceo_password()
    return hmac.compare_digest(password.encode("utf-8"), expected.encode("utf-8"))


def verify_api_key(key: str) -> bool:
    expected = config.api_key()
    return hmac.compare_digest(key.encode("utf-8"), expected.encode("utf-8"))


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    parts = header.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def require_auth(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> AuthContext:
    """X-API-Key 또는 Authorization: Bearer <대표 세션 토큰> 인증."""
    if x_api_key and verify_api_key(x_api_key):
        return AuthContext(kind="api_key", name="API 직원")

    token = _bearer_token(request)
    if token:
        payload = verify_session_token(token)
        return AuthContext(
            kind="ceo",
            name=f"{payload.get('name', config.CEO_NAME)} 대표",
            jti=payload.get("jti"),
            exp=payload.get("exp"),
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="인증이 필요합니다. X-API-Key 헤더 또는 대표 로그인 토큰(Authorization: Bearer)을 보내주세요.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_ceo(auth: AuthContext = Depends(require_auth)) -> AuthContext:
    if auth.kind != "ceo":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="이 작업은 대표님(CEO) 로그인 토큰으로만 수행할 수 있습니다.",
        )
    return auth
