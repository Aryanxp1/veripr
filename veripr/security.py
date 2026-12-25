from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from typing import Callable, Literal

from fastapi import Request
from pydantic import BaseModel, Field

SESSION_COOKIE_NAME = "veripr_session"
_USER_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_PROCESS_SESSION_SECRET = secrets.token_hex(32)


class AuthPrincipal(BaseModel):
    user_id: str
    auth_method: Literal["bearer", "header", "session", "local", "device", "desktop"]
    is_admin: bool = False
    device_id: str | None = None
    scopes: list[str] = Field(default_factory=list)


DeviceTokenResolver = Callable[[str], AuthPrincipal | None]


def is_public_deployment() -> bool:
    """Return True when deployed publicly or explicitly marked public (fail-closed defaults)."""
    if os.getenv("VERIPR_PUBLIC_DEPLOY") == "1":
        return True
    if os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_HOSTNAME"):
        return True
    if os.getenv("VERIPR_DISALLOW_LOCAL_PATHS") == "1":
        return True
    return False


def is_host_mutation_blocked() -> bool:
    """Disable host mutations (patch apply, PR comments, local daemon spawn, heavy live bench) on public deploys."""
    return is_public_deployment() and os.getenv("VERIPR_PUBLIC_ALLOW_HOST_MUTATIONS") != "1"


def _session_secret_bytes() -> bytes:
    configured = (os.getenv("VERIPR_SESSION_SECRET") or "").strip()
    if configured:
        return configured.encode("utf-8")
    return _PROCESS_SESSION_SECRET.encode("utf-8")


def configured_user_tokens() -> dict[str, str]:
    """
    Parse configured API tokens from environment:
      - VERIPR_API_KEYS: JSON dict {"alice": "tok_a", "bob": "tok_b"} or "alice:tok_a,bob:tok_b"
      - VERIPR_ACCESS_TOKEN: single admin token mapped to user_id "admin"
    """
    tokens: dict[str, str] = {}
    raw_multi = (os.getenv("VERIPR_API_KEYS") or "").strip()
    if raw_multi:
        parsed_json = False
        if raw_multi.startswith("{"):
            try:
                data = json.loads(raw_multi)
                if isinstance(data, dict):
                    for k, v in data.items():
                        uid = str(k).strip()
                        tok = str(v).strip()
                        if _USER_ID_RE.match(uid) and tok:
                            tokens[uid] = tok
                    parsed_json = True
            except json.JSONDecodeError:
                parsed_json = False
        if not parsed_json:
            for item in raw_multi.split(","):
                item = item.strip()
                if ":" not in item:
                    continue
                uid, tok = item.split(":", 1)
                uid = uid.strip()
                tok = tok.strip()
                if _USER_ID_RE.match(uid) and tok:
                    tokens[uid] = tok

    admin_tok = (os.getenv("VERIPR_ACCESS_TOKEN") or "").strip()
    if admin_tok:
        tokens.setdefault("admin", admin_tok)
    return tokens


def is_desktop_mode() -> bool:
    return os.getenv("VERIPR_DESKTOP_MODE") == "1"


def auth_is_required() -> bool:
    return bool(configured_user_tokens()) or is_public_deployment() or (
        is_desktop_mode() and bool((os.getenv("VERIPR_DESKTOP_TOKEN") or "").strip())
    )


def verify_token(token: str, *, auth_method: Literal["bearer", "header"] = "bearer") -> AuthPrincipal | None:
    """Constant-time scan over ALL configured user tokens without short-circuiting."""
    candidate = (token or "").strip()
    if not candidate:
        return None
    tokens = configured_user_tokens()
    if not tokens:
        return None
    matched_uid: str | None = None
    for uid, expected in tokens.items():
        if hmac.compare_digest(candidate, expected):
            matched_uid = uid
    if matched_uid is None:
        return None
    return AuthPrincipal(user_id=matched_uid, auth_method=auth_method, is_admin=(matched_uid == "admin"))


def _sign_session_payload(payload: str) -> str:
    return hmac.new(_session_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def create_session_token(user_id: str, ttl_seconds: int = 43200) -> str:
    if not _USER_ID_RE.match(user_id):
        raise ValueError(f"Invalid user_id: {user_id!r}")
    exp = int(time.time()) + max(60, int(ttl_seconds))
    payload = f"{user_id}.{exp}"
    sig = _sign_session_payload(payload)
    return f"{payload}.{sig}"


_SESSION_LOCK = threading.Lock()
_REVOKED_SESSIONS: dict[str, int] = {}


def _prune_revoked_sessions_locked(now: int) -> None:
    expired = [digest for digest, exp in _REVOKED_SESSIONS.items() if exp < now]
    for digest in expired:
        _REVOKED_SESSIONS.pop(digest, None)


def _session_digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def revoke_session_token(raw: str) -> None:
    """Revoke a signed session cookie server-side until its expiry timestamp."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return
    parts = cleaned.rsplit(".", 2)
    exp = int(time.time()) + 43200
    if len(parts) == 3 and parts[1].isdigit():
        exp = max(int(parts[1]), int(time.time()))
    now = int(time.time())
    digest = _session_digest(cleaned)
    with _SESSION_LOCK:
        _prune_revoked_sessions_locked(now)
        _REVOKED_SESSIONS[digest] = exp


def _is_session_revoked(raw: str) -> bool:
    now = int(time.time())
    digest = _session_digest(raw)
    with _SESSION_LOCK:
        if len(_REVOKED_SESSIONS) > 1024:
            _prune_revoked_sessions_locked(now)
        exp = _REVOKED_SESSIONS.get(digest)
        if exp is None:
            return False
        if exp < now:
            _REVOKED_SESSIONS.pop(digest, None)
            return False
        return True


def verify_session_token(raw: str) -> AuthPrincipal | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    if _is_session_revoked(cleaned):
        return None
    parts = cleaned.rsplit(".", 2)
    if len(parts) != 3:
        return None
    user_id, exp_str, sig = parts
    if not _USER_ID_RE.match(user_id) or not exp_str.isdigit():
        return None
    exp = int(exp_str)
    if exp < int(time.time()):
        return None
    expected_sig = _sign_session_payload(f"{user_id}.{exp_str}")
    if not hmac.compare_digest(sig, expected_sig):
        return None
    tokens = configured_user_tokens()
    if user_id == "local":
        if tokens or is_public_deployment():
            return None
        return AuthPrincipal(user_id="local", auth_method="session", is_admin=True)
    if user_id not in tokens:
        return None
    return AuthPrincipal(user_id=user_id, auth_method="session", is_admin=(user_id == "admin"))


def resolve_request_principal(
    request: Request,
    *,
    device_token_resolver: DeviceTokenResolver | None = None,
) -> tuple[AuthPrincipal | None, str]:
    """Authenticate via desktop token, device token, Bearer token, X-VeriPR-Token header, or signed HttpOnly session cookie."""
    tokens = configured_user_tokens()
    desktop_tok = (os.getenv("VERIPR_DESKTOP_TOKEN") or "").strip() if is_desktop_mode() else ""

    desktop_ok = False
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        supplied = auth_header[7:].strip()
        if desktop_tok and hmac.compare_digest(supplied, desktop_tok):
            desktop_ok = True
        elif supplied.startswith("vprd_") and device_token_resolver is not None:
            dev_principal = device_token_resolver(supplied)
            if dev_principal is not None:
                return dev_principal, ""
            return None, "Unauthorized: invalid or revoked device token."
        else:
            principal = verify_token(supplied, auth_method="bearer")
            if principal is not None:
                return principal, ""
            return None, "Unauthorized: invalid Bearer token."

    if not desktop_ok:
        header_tok = (request.headers.get("x-veripr-token") or "").strip()
        if header_tok:
            if desktop_tok and hmac.compare_digest(header_tok, desktop_tok):
                desktop_ok = True
            elif header_tok.startswith("vprd_") and device_token_resolver is not None:
                dev_principal = device_token_resolver(header_tok)
                if dev_principal is not None:
                    return dev_principal, ""
                return None, "Unauthorized: invalid or revoked device token."
            else:
                principal = verify_token(header_tok, auth_method="header")
                if principal is not None:
                    return principal, ""
                return None, "Unauthorized: invalid X-VeriPR-Token."

    cookie_tok = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if cookie_tok:
        principal = verify_session_token(cookie_tok)
        if principal is not None:
            return principal, ""
        if tokens or is_public_deployment():
            return None, "Unauthorized: invalid or expired session cookie."

    if desktop_ok:
        if tokens or is_public_deployment():
            return None, "Authentication required: supply Bearer token, X-VeriPR-Token, or sign in via /api/auth/login."
        return AuthPrincipal(user_id="local", auth_method="desktop", is_admin=True), ""
    if desktop_tok:
        return None, "Desktop authentication required: supply X-VeriPR-Token."
    if tokens:
        return None, "Authentication required: supply Bearer token, X-VeriPR-Token, or sign in via /api/auth/login."
    if is_public_deployment():
        return None, "Public deployment is locked by default until VERIPR_API_KEYS or VERIPR_ACCESS_TOKEN is configured."
    return AuthPrincipal(user_id="local", auth_method="local", is_admin=True), ""


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return max(1, val)
    except ValueError:
        return default


def rate_limit_config(bucket: str) -> tuple[int, float]:
    if bucket == "auth":
        return _int_env("VERIPR_RATE_LIMIT_AUTH", 10), 60.0
    if bucket == "expensive":
        return _int_env("VERIPR_RATE_LIMIT_EXPENSIVE", 12), 60.0
    if bucket == "mutation":
        return _int_env("VERIPR_RATE_LIMIT_MUTATION", 40), 60.0
    return _int_env("VERIPR_RATE_LIMIT_READ", 120), 60.0


def classify_rate_limit_bucket(method: str, path: str) -> str | None:
    if not path.startswith("/api/") or path == "/api/health":
        return None
    if path in {"/api/auth/login", "/api/cloud/pairing/complete"}:
        return "auth"
    if path in {
        "/api/review",
        "/api/review/stream",
        "/api/trajectories/counterfactual-demo",
        "/api/benchmark/e2e/run",
    }:
        return "expensive"
    if method.upper() == "POST" and path == "/api/cloud/jobs":
        return "expensive"
    if path.startswith("/api/trajectories/") and ("/branch" in path):
        return "expensive"
    if method.upper() in {"POST", "PUT", "PATCH", "DELETE"} or path.startswith("/api/v1/"):
        return "mutation"
    return "read"


class InMemoryRateLimiter:
    """Thread-safe bounded sliding-window per-(bucket, principal/IP) rate limiter."""

    def __init__(self, *, max_keys: int = 4096) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._max_keys = max(64, int(max_keys))
        self._ops = 0

    def _prune_locked(self, cutoff: float) -> None:
        stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            self._hits.pop(k, None)
        while len(self._hits) >= self._max_keys:
            oldest_key = min(self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0)
            self._hits.pop(oldest_key, None)

    def check(self, key: str, bucket: str, limit: int, window_s: float = 60.0) -> tuple[bool, int, int]:
        if os.getenv("VERIPR_DISABLE_RATE_LIMIT") == "1":
            return True, limit, 0
        now = time.monotonic()
        cutoff = now - window_s
        slot = (bucket, key)
        with self._lock:
            self._ops += 1
            if self._ops % 256 == 0 or (slot not in self._hits and len(self._hits) >= self._max_keys):
                self._prune_locked(cutoff)
            dq = self._hits.get(slot)
            if dq is None:
                dq = deque()
                self._hits[slot] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(math.ceil(window_s - (now - dq[0]))))
                return False, 0, retry_after
            dq.append(now)
            remaining = max(0, limit - len(dq))
            return True, remaining, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._ops = 0
