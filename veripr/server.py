from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
import queue
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import ReviewCancelled, VeriPRAgent
from .anchor import anchor_or_relocate, build_unified_patch, compute_line_diff, validate_patch_targets
from .benchmark import (
    _DEFAULT_E2E_REPORT,
    load_last_e2e_report,
    load_public_pr_results,
    run_benchmark,
    run_e2e_benchmark,
)
from .control_plane import ControlPlaneStore, DeviceConnectionHub
from .control_plane_models import (
    AllowedReposUpdateRequest,
    DesktopPairRequest,
    DesktopSetupRequest,
    DeviceCapabilities,
    JobCreateRequest,
    PairingCompleteRequest,
    PairingStartRequest,
    PushTokenRegisterRequest,
    SyncedRunPayload,
)
from .desktop_setup import (
    build_device_capabilities,
    detect_local_dependencies,
    load_desktop_config,
    save_allowed_repos,
    save_desktop_setup,
)
from .device_bridge import LocalDeviceBridge
from .diff_parser import load_git_diff, parse_unified_diff
from .evaluation import evaluate_finding
from .github_bridge import apply_approved_patch, fetch_github_pr_diff, post_github_pr_comment, resolve_target_input
from .paths import resolve_veripr_home
from .memory import VeriPRMemoryStore
from .approval_auth import verify_webauthn_registration
from .models import ApprovalProofPayload, ApprovalSource, Finding, ReviewRun, compute_finding_patch_hash, compute_patch_hash
from .observatory_proxy import forward_trajectdb_request, is_allowed_host, is_desktop_ui_origin, is_same_origin_request
from .remote_worker import RemoteJobWorker, execute_remote_pr_job, validate_remote_pr_ref
from .reporting import build_compare_payload, render_export_html, render_export_sarif
from .rules import TeamRuleEngine
from .sandbox import docker_daemon_available, is_sandbox_disabled_on_public_deploy, verify_patch_in_sandbox
from .secret_store import EncryptedSecretStore
from .security import (
    AuthPrincipal,
    InMemoryRateLimiter,
    SESSION_COOKIE_NAME,
    SQLiteRateLimiter,
    SQLiteSessionRevocationStore,
    _int_env,
    auth_is_required,
    channel_id_for_principal,
    classify_rate_limit_bucket,
    configured_user_tokens,
    create_session_token,
    is_desktop_mode,
    is_host_mutation_blocked,
    is_public_deployment,
    rate_limit_config,
    resolve_request_principal,
    revoke_session_token,
    verify_token,
)
from .tools import ObservationLedger
from .trajectory import (
    VeriPRTrajectLayer,
    canonical_trace_id,
    compile_owned_query,
    default_trajectdb_url,
    preset_sql_queries,
    run_counterfactual_demo,
    sanitize_branch_name,
    validate_readonly_sql,
)

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ASSETS_DIR = _WEB_DIR / "assets"
_STATIC_DIR = _WEB_DIR / "static"

_OWNER_TRACE_RE = re.compile(r"^traces/([0-9a-f]{32})/(tree|timeline)$")
_OBS_GET_EXACT = {"stats", "autocomplete", "branches", "health"}
_OBS_GET_TRACE_RE = re.compile(r"^traces/[A-Za-z0-9._-]+/(tree|cache|timeline)$")
_OBS_POST_EXACT = {"branches/diff", "experiments/diff", "search/hybrid", "failures/cluster"}
_OBS_POST_REPLAY_RE = re.compile(r"^replay/[A-Za-z0-9._-]+/[0-9]+$")
_LOCAL_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}


_PUBLIC_API_ALLOWLIST = {
    ("GET", "/api/health"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/ui-session"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/me"),
    ("GET", "/api/benchmark/e2e"),
    ("GET", "/api/benchmark/public-prs"),
    ("POST", "/api/cloud/pairing/complete"),
}


class LoginRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=512)


class UiSessionUnlockRequest(BaseModel):
    unlock_code: str = Field(..., min_length=1, max_length=512)


class ReviewRequest(BaseModel):
    repo_path: str = Field(..., min_length=1)
    mode: Literal["auto", "workspace", "staged", "range", "commit", "scan"] = "auto"
    base_ref: str | None = None
    head_ref: str | None = None
    commit: str | None = None
    pr_ref: str | None = None
    model: str | None = None
    include_paths: list[str] | None = None
    exclude_globs: list[str] | None = None
    max_files: int = Field(default=12, ge=1, le=50)


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str = ""
    challenge_id: str = Field(default="", max_length=128)
    patch_hash: str = Field(default="", max_length=128)
    approval_proof: ApprovalProofPayload | None = None


class WebAuthnRegOptionsRequest(BaseModel):
    label: str = Field(default="Passkey", max_length=120)
    enrollment_token: str = Field(..., min_length=1, max_length=512)


class WebAuthnRegVerifyRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=128)
    client_data_json_b64: str = Field(..., min_length=1, max_length=8192)
    attestation_object_b64: str = Field(..., min_length=1, max_length=16384)
    credential_id_b64: str = Field(default="", max_length=512)
    label: str = Field(default="Passkey", max_length=120)
    enrollment_token: str = Field(..., min_length=1, max_length=512)


class PostPRRequest(BaseModel):
    pr_ref: str = Field(..., min_length=3)


class ApplyPatchRequest(BaseModel):
    approval_token: str = Field(default="", max_length=256)
    allow_unverified_override: bool = False
    override_reason: str = Field(default="", max_length=1000)


class TrajectQueryRequest(BaseModel):
    sql: str = Field(..., min_length=1)


class OwnedTrajectoryPresetRequest(BaseModel):
    preset_id: str = Field(..., min_length=1, max_length=64)


class BranchReviewRequest(BaseModel):
    from_step: int = Field(default=0, ge=0)
    branch_name: str | None = None
    model: str | None = None
    rule_preset: str | None = None
    rule_override_text: str | None = None
    prompt_override: str | None = None
    min_faithfulness: float | None = Field(default=None, ge=0.0, le=1.0)
    enable_fact_check: bool | None = None


class CounterfactualDemoRequest(BaseModel):
    run_id: str | None = None
    alt_model: str | None = None
    rule_preset: str = "security_api.md"


class GateProbeRequest(BaseModel):
    path: str = Field(default="api/orders.py", min_length=1, max_length=160)
    source_code: str = Field(..., min_length=1, max_length=12000)
    title: str = Field(..., min_length=1, max_length=240)
    claim: str = Field(..., min_length=1, max_length=2500)
    existing_code: str = Field(default="", max_length=4000)
    suggestion_code: str = Field(default="", max_length=4000)
    citation_id: str = Field(default="obs-000001", max_length=64)
    category: Literal["bug", "security", "performance", "maintainability", "test", "style", "documentation", "other"] = "security"
    severity: Literal["critical", "high", "medium", "low"] = "high"


def _is_cloud_restricted() -> bool:
    return is_public_deployment()


def _enforce_local_path_policy(resolved_dir: Path, is_remote: bool) -> None:
    """Prevent arbitrary host filesystem scans when deployed on a public cloud host."""
    if is_remote or not _is_cloud_restricted():
        return
    roots = {Path.home() / ".veripr", resolve_veripr_home()}
    allowed_roots: list[str] = []
    for base in roots:
        allowed_roots.append(os.path.realpath(str(base / "clones")))
        allowed_roots.append(os.path.realpath(str(base / "demo_counterfactual_repo")))
    target_real = os.path.realpath(str(resolved_dir))
    for root in allowed_roots:
        try:
            if os.path.commonpath([root, target_real]) == root:
                return
        except ValueError:
            continue
    raise HTTPException(
        status_code=403,
        detail=(
            "Local filesystem repository paths are disabled on public cloud deployments. "
            "Pass a GitHub repo or PR URL (https://github.com/owner/repo) or run the counterfactual demo."
        ),
    )


class _SSESafeGZipMiddleware(GZipMiddleware):
    """Compress static assets & JSON while keeping SSE streams completely unbuffered."""

    async def __call__(self, scope, receive, send) -> None:  # type: ignore[override]
        if scope.get("type") == "http" and str(scope.get("path") or "").endswith("/stream"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _principal_owner_id(request: Request) -> str:
    principal: AuthPrincipal | None = getattr(request.state, "principal", None)
    if principal is not None:
        return principal.user_id
    return "local"


def _require_trajectdb_admin(request: Request, action: str) -> AuthPrincipal:
    principal: AuthPrincipal | None = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not principal.is_admin:
        scope = "public/multi-tenant deployments" if is_public_deployment() else "multi-tenant deployments"
        raise HTTPException(
            status_code=403,
            detail=(
                f"Forbidden: {action} is admin-only on {scope} until owner-scoped trace access is enforced."
            ),
        )
    return principal


def _rate_limit_key(request: Request, principal: AuthPrincipal | None) -> str:
    if principal is not None:
        return f"user:{principal.user_id}"
    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


def create_app(db_path: str | Path | None = None) -> FastAPI:
    public_deploy = is_public_deployment()
    memory = VeriPRMemoryStore(db_path)
    control_plane = ControlPlaneStore(memory.db_path)
    remote_worker = RemoteJobWorker(control_plane, memory)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        control_plane.recover_interrupted_approval_reservations()
        control_plane.recover_expired_remote_jobs(
            reason="Server startup recovered interrupted remote job."
        )
        remote_worker.start()
        try:
            yield
        finally:
            remote_worker.stop(timeout=5.0)

    app = FastAPI(
        title="VeriPR Studio",
        version="0.3.1",
        docs_url=None if public_deploy else "/api/docs",
        redoc_url=None if public_deploy else "/api/redoc",
        lifespan=_lifespan,
    )
    app.add_middleware(_SSESafeGZipMiddleware, minimum_size=500)
    device_hub = DeviceConnectionHub()
    secret_store = EncryptedSecretStore()
    device_bridge = LocalDeviceBridge(memory, secret_store)
    limiter = InMemoryRateLimiter()
    persistent_limiter = SQLiteRateLimiter(memory.db_path)
    session_revocations = SQLiteSessionRevocationStore(memory.db_path)
    tdb_cache_lock = threading.Lock()
    tdb_status_cache: dict[str, Any] = {"url": "", "ts": 0.0, "data": None}

    def _resolve_device_token(raw_token: str) -> AuthPrincipal | None:
        auth = control_plane.authenticate_device_token(raw_token)
        if auth is None:
            return None
        dev, owner_id, scopes = auth
        return AuthPrincipal(
            user_id=owner_id,
            auth_method="device",
            is_admin=False,
            device_id=dev.device_id,
            scopes=scopes,
        )

    app.state.control_plane = control_plane
    app.state.device_hub = device_hub
    app.state.secret_store = secret_store
    app.state.device_bridge = device_bridge
    app.state.remote_worker = remote_worker
    app.state.persistent_limiter = persistent_limiter
    app.state.session_revocations = session_revocations
    local_ui_unlock_code = (
        ""
        if (public_deploy or configured_user_tokens())
        else ((os.getenv("VERIPR_UI_APPROVAL_SECRET") or "").strip() or secrets.token_urlsafe(24))
    )
    app.state.local_ui_unlock_code = local_ui_unlock_code

    def _require_webauthn_enrollment_authority(
        request: Request,
        enrollment_token: str,
        *,
        cloud: bool = False,
    ) -> tuple[AuthPrincipal, str]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        if principal.auth_method == "device":
            raise HTTPException(
                status_code=403,
                detail="Paired devices cannot enroll WebAuthn passkeys.",
            )
        store = control_plane if cloud else memory
        tok_id, tok_err = store.validate_enrollment_token(enrollment_token, principal.user_id)
        if tok_err or not tok_id:
            raise HTTPException(
                status_code=403,
                detail=(
                    tok_err
                    or "WebAuthn passkey enrollment requires a valid, unexpired, one-time enrollment_token "
                    "(mint with `veripr auth issue-enrollment-token --owner <user>`)."
                ),
            )
        return principal, tok_id

    def _allowed_webauthn_rp_and_origins(request: Request) -> tuple[str, set[str]]:
        raw_host = (request.headers.get("host") or "127.0.0.1").split(":", 1)[0].strip().lower()
        rp_id = raw_host or "127.0.0.1"
        origins: set[str] = set()
        req_origin = (request.headers.get("origin") or "").strip().lower().rstrip("/")
        if req_origin and is_same_origin_request(request):
            origins.add(req_origin)
        full_host = (request.headers.get("host") or rp_id).strip().lower()
        origins.add(f"{request.url.scheme}://{full_host}".rstrip("/"))
        if rp_id in {"127.0.0.1", "localhost", "testserver"}:
            origins.update({
                f"http://{full_host}",
                f"https://{full_host}",
                "http://127.0.0.1:8787",
                "http://localhost:8787",
                "http://localhost:3030",
                "http://127.0.0.1:3030",
                "http://testserver",
                "https://testserver",
            })
        return rp_id, origins

    def _require_trusted_ui_approval_channel(request: Request) -> tuple[AuthPrincipal, ApprovalSource, str, bool]:
        """Returns (principal, ui_source, channel_id, require_webauthn_only)."""
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        channel_id = channel_id_for_principal(principal)
        if principal.auth_method == "desktop":
            # Desktop plaintext/DPAPI keys cannot prove independent human presence; require WebAuthn UV=1.
            return principal, "desktop_ui", channel_id, True
        if principal.auth_method == "session":
            return principal, "studio_ui", channel_id, True
        raise HTTPException(
            status_code=403,
            detail=(
                "Human patch approval requires an authenticated UI session backed by a WebAuthn passkey "
                "(UV=1). Direct API keys, desktop plaintext keys, unauthenticated localhost calls, and spoofed client headers are rejected."
            ),
        )

    def _require_trusted_cloud_approval_channel(request: Request) -> tuple[AuthPrincipal, str, bool]:
        """Returns (principal, channel_id, require_webauthn_only)."""
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        channel_id = channel_id_for_principal(principal)
        if principal.auth_method == "device":
            if "runs:decide" not in principal.scopes:
                raise HTTPException(status_code=403, detail="Device token missing required scope: runs:decide")
            return principal, channel_id, False
        if principal.auth_method == "desktop":
            return principal, channel_id, True
        if principal.auth_method == "session":
            return principal, channel_id, True
        raise HTTPException(
            status_code=403,
            detail=(
                "Cloud approval requires a WebAuthn passkey (UV=1) or a paired mobile device with a "
                "biometric-gated approval key; raw API keys and device scopes alone cannot manufacture human approval."
            ),
        )

    def _cached_tdb_status(*, force: bool = False) -> dict[str, object]:
        url = default_trajectdb_url()
        now = time.monotonic()
        with tdb_cache_lock:
            if not force and tdb_status_cache["data"] is not None and tdb_status_cache["url"] == url and (now - float(tdb_status_cache["ts"])) < 3.0:
                return dict(tdb_status_cache["data"])
        fresh = VeriPRTrajectLayer(url=url, timeout=0.4).status()
        with tdb_cache_lock:
            tdb_status_cache["url"] = url
            tdb_status_cache["ts"] = time.monotonic()
            tdb_status_cache["data"] = dict(fresh)
        return fresh

    def _invalidate_tdb_cache() -> None:
        with tdb_cache_lock:
            tdb_status_cache["ts"] = 0.0
            tdb_status_cache["data"] = None
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="assets")
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.middleware("http")
    async def host_and_security_headers(request: Request, call_next):
        host_header = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
        if not is_allowed_host(host_header):
            return JSONResponse({"detail": f"Forbidden Host header: {host_header}"}, status_code=403)
        req_origin = (request.headers.get("origin") or "").strip()
        is_tauri_desktop_origin = is_desktop_mode() and is_desktop_ui_origin(req_origin)
        if request.method.upper() == "OPTIONS" and is_tauri_desktop_origin:
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": req_origin,
                    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type,Authorization,X-VeriPR-Token",
                    "Access-Control-Allow-Credentials": "true",
                },
            )
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not is_same_origin_request(request):
            return JSONResponse({"detail": "Cross-origin state-changing requests are forbidden."}, status_code=403)

        path = request.url.path
        method = request.method.upper()
        principal: AuthPrincipal | None = None
        if path.startswith("/api/"):
            principal, auth_msg = resolve_request_principal(
                request,
                device_token_resolver=_resolve_device_token,
                revocation_store=session_revocations,
            )
            request.state.principal = principal
            is_public_route = (method, path) in _PUBLIC_API_ALLOWLIST or method == "OPTIONS"
            if not is_public_route and principal is None:
                auth_lim, auth_win = rate_limit_config("auth")
                allowed, _, retry_after = persistent_limiter.check(_rate_limit_key(request, None), "auth", auth_lim, auth_win)
                if not allowed:
                    return JSONResponse(
                        {"detail": f"Rate limit exceeded for unauthenticated requests. Retry after {retry_after}s."},
                        status_code=429,
                        headers={
                            "Retry-After": str(retry_after),
                            "X-RateLimit-Limit": str(auth_lim),
                            "X-RateLimit-Remaining": "0",
                        },
                    )
                return JSONResponse({"detail": auth_msg or "Unauthorized"}, status_code=401)
            if (
                principal is not None
                and principal.auth_method == "device"
                and not (path.startswith("/api/cloud/") or path in {"/api/health", "/api/auth/me"})
            ):
                return JSONResponse(
                    {"detail": "Forbidden: device tokens are restricted to /api/cloud/* endpoints."},
                    status_code=403,
                )
            bucket = classify_rate_limit_bucket(method, path)
            if bucket is not None:
                lim, win = rate_limit_config(bucket)
                active_limiter = persistent_limiter if bucket in {"auth", "approval", "expensive", "mutation"} else limiter
                allowed, remaining, retry_after = active_limiter.check(_rate_limit_key(request, principal), bucket, lim, win)
                if not allowed:
                    return JSONResponse(
                        {"detail": f"Rate limit exceeded for '{bucket}' endpoint. Retry after {retry_after}s."},
                        status_code=429,
                        headers={
                            "Retry-After": str(retry_after),
                            "X-RateLimit-Limit": str(lim),
                            "X-RateLimit-Remaining": "0",
                        },
                    )
        else:
            request.state.principal = None

        response = await call_next(request)
        if is_tauri_desktop_origin:
            response.headers["Access-Control-Allow-Origin"] = req_origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def _spa_index(request: Request) -> str:
        html = (_WEB_DIR / "index.html").read_text(encoding="utf-8")
        origin = f"{request.url.scheme}://{request.headers.get('host') or '127.0.0.1:8787'}"
        snippet = f"<script>window.__VERIPR_STUDIO_ORIGIN__={json.dumps(origin)};</script>"
        return html.replace("</head>", snippet + "\n</head>", 1)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        return _spa_index(request)

    @app.get("/favicon.svg")
    def favicon() -> FileResponse:
        path = _WEB_DIR / "favicon.svg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Favicon not found")
        return FileResponse(path, media_type="image/svg+xml")

    @app.get("/provider-icons-NOTICE.txt")
    def provider_notice() -> FileResponse:
        path = _WEB_DIR / "provider-icons-NOTICE.txt"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Notice not found")
        return FileResponse(path, media_type="text/plain")

    def _session_cookie_flags(request: Request) -> dict[str, object]:
        origin = (request.headers.get("origin") or "").strip().lower()
        tauri_origin = is_desktop_mode() and (
            origin.startswith("tauri://localhost")
            or origin.startswith("http://tauri.localhost")
            or origin.startswith("https://tauri.localhost")
        )
        if tauri_origin:
            return {"httponly": True, "samesite": "none", "secure": True, "path": "/"}
        return {
            "httponly": True,
            "samesite": "lax",
            "secure": request.url.scheme == "https" or is_public_deployment(),
            "path": "/",
        }

    @app.post("/api/auth/login")
    def auth_login(req: LoginRequest, request: Request) -> JSONResponse:
        principal = verify_token(req.token, auth_method="bearer")
        if principal is None:
            return JSONResponse({"detail": "Invalid access token."}, status_code=401)
        # Ordinary API-key login ALWAYS creates session_kind="api_key" — never qualifies as interactive approval.
        tok = create_session_token(principal.user_id, session_kind="api_key")
        resp = JSONResponse(
            {
                "ok": True,
                "user_id": principal.user_id,
                "is_admin": principal.is_admin,
                "auth_method": "session",
                "session_kind": "api_key",
            }
        )
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=tok,
            max_age=43200,
            **_session_cookie_flags(request),
        )
        return resp

    @app.post("/api/auth/ui-session")
    def auth_ui_session(req: UiSessionUnlockRequest, request: Request) -> JSONResponse:
        import hmac as _hmac

        expected = str(getattr(app.state, "local_ui_unlock_code", "") or "")
        if not expected or is_public_deployment() or configured_user_tokens():
            return JSONResponse(
                {"detail": "Local UI unlock is disabled on public or multi-user deployments; use /api/auth/login + WebAuthn passkey."},
                status_code=403,
            )
        if not _hmac.compare_digest(req.unlock_code.strip(), expected):
            return JSONResponse({"detail": "Invalid local UI unlock code."}, status_code=401)
        tok = create_session_token("local", session_kind="interactive")
        resp = JSONResponse(
            {"ok": True, "user_id": "local", "is_admin": True, "auth_method": "session", "session_kind": "interactive"}
        )
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=tok,
            max_age=43200,
            **_session_cookie_flags(request),
        )
        return resp

    @app.get("/api/auth/approval-credentials")
    def list_approval_credentials_api(request: Request) -> dict[str, object]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        creds = memory.list_approval_credentials(principal.user_id)
        return {"count": len(creds), "credentials": creds}

    @app.delete("/api/auth/approval-credentials/{credential_id}")
    def revoke_approval_credential_api(credential_id: str, request: Request) -> dict[str, object]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        if principal.auth_method == "device":
            raise HTTPException(status_code=403, detail="Paired devices cannot revoke approval credentials.")
        ok = memory.revoke_approval_credential(credential_id, principal.user_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Approval credential not found.")
        return {"ok": True, "credential_id": credential_id}

    @app.post("/api/auth/approval-credentials/webauthn/register/options")
    def webauthn_reg_options(req: WebAuthnRegOptionsRequest, request: Request) -> dict[str, object]:
        principal, tok_id = _require_webauthn_enrollment_authority(request, req.enrollment_token, cloud=False)
        rp_id, _ = _allowed_webauthn_rp_and_origins(request)
        return memory.create_webauthn_registration_challenge(
            owner_id=principal.user_id,
            rp_id=rp_id,
            enrollment_token_id=tok_id,
            label=req.label,
        )

    @app.post("/api/auth/approval-credentials/webauthn/register/verify")
    def webauthn_reg_verify(req: WebAuthnRegVerifyRequest, request: Request) -> dict[str, object]:
        principal, _ = _require_webauthn_enrollment_authority(request, req.enrollment_token, cloud=False)
        chal, err = memory.consume_webauthn_registration_challenge(
            req.challenge_id, principal.user_id, req.enrollment_token
        )
        if err or chal is None:
            raise HTTPException(status_code=409, detail=err or "Invalid registration challenge.")
        _, allowed_origins = _allowed_webauthn_rp_and_origins(request)
        try:
            verified = verify_webauthn_registration(
                client_data_json_b64=req.client_data_json_b64,
                expected_challenge_b64url=chal["challenge"],
                expected_rp_id=chal["rp_id"],
                allowed_origins=allowed_origins,
                attestation_object_b64=req.attestation_object_b64,
                credential_id_b64=req.credential_id_b64,
            )
            cred = memory.register_approval_credential(
                credential_id=verified["credential_id"],
                owner_id=principal.user_id,
                kind="webauthn",
                public_key_pem=verified["public_key_pem"],
                algorithm=verified["algorithm"],
                label=req.label or chal["label"] or "Passkey",
                rp_id=verified["rp_id"],
                sign_count=verified["sign_count"],
                attestation_format=verified["attestation_format"],
                hardware_attestation_verified=verified["hardware_attestation_verified"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "credential": cred}

    @app.post("/api/auth/approval-credentials/device-key")
    def enroll_desktop_device_key(request: Request) -> dict[str, object]:
        raise HTTPException(
            status_code=410,
            detail=(
                "Local desktop device-key enrollment is disabled because plaintext or DPAPI-encrypted keys "
                "cannot independently prove human presence against same-user processes. Enroll a WebAuthn "
                "passkey (UV=1) using a one-time enrollment token instead."
            ),
        )

    @app.post("/api/auth/logout")
    def auth_logout(request: Request) -> JSONResponse:
        revoke_session_token(
            request.cookies.get(SESSION_COOKIE_NAME) or "",
            revocation_store=session_revocations,
        )
        resp = JSONResponse({"ok": True})
        flags = _session_cookie_flags(request)
        resp.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path=str(flags["path"]),
            secure=bool(flags["secure"]),
            httponly=bool(flags["httponly"]),
            samesite=str(flags["samesite"]),
        )
        return resp

    @app.get("/api/auth/me")
    def auth_me(request: Request) -> dict[str, object]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        creds = memory.list_approval_credentials(principal.user_id) if principal is not None else []
        return {
            "authenticated": principal is not None,
            "user_id": principal.user_id if principal is not None else None,
            "auth_method": principal.auth_method if principal is not None else None,
            "session_kind": principal.session_kind if principal is not None else "none",
            "is_admin": bool(principal.is_admin) if principal is not None else False,
            "auth_required": auth_is_required(),
            "public_deploy": is_public_deployment(),
            "has_webauthn_credential": any(c["kind"] == "webauthn" for c in creds),
            "approval_credential_count": len(creds),
        }

    @app.get("/api/health")
    def health(request: Request) -> dict[str, object]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        sb_disabled = is_sandbox_disabled_on_public_deploy()
        if is_public_deployment() and principal is None:
            return {
                "ok": True,
                "public_deploy": True,
                "host_mutations_disabled": is_host_mutation_blocked(),
                "auth_required": auth_is_required(),
                "authenticated": False,
                "sandbox_disabled_public": sb_disabled,
            }
        tdb_status = _cached_tdb_status()
        sb_docker_ok = False if sb_disabled else docker_daemon_available(timeout=0.5)[0]
        db_str = str(memory.db_path).replace("\\", "/")
        env_storage = (os.getenv("VERIPR_STORAGE_MODE") or "").strip()
        is_tmp_db = db_str.startswith("/tmp/") or "/temp/" in db_str.lower()
        if env_storage == "ephemeral_demo" or (public_deploy and is_tmp_db):
            storage_mode = "ephemeral_tmp"
            storage_durable = False
        elif env_storage == "persistent_disk":
            storage_mode = "persistent_disk"
            storage_durable = not is_tmp_db
        else:
            storage_mode = "local_disk"
            storage_durable = not (public_deploy and is_tmp_db)
        return {
            "ok": True,
            "has_llm_key": bool(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "has_future_agi_keys": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")),
            "has_github_token": bool(os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")),
            "cloud_restricted": _is_cloud_restricted(),
            "public_deploy": is_public_deployment(),
            "host_mutations_disabled": is_host_mutation_blocked(),
            "auth_required": auth_is_required(),
            "authenticated": principal is not None,
            "user_id": principal.user_id if principal is not None else None,
            "sandbox_disabled_public": sb_disabled,
            "sandbox_docker_available": sb_docker_ok,
            "storage_mode": storage_mode,
            "storage_durable": storage_durable,
            "model": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
            "fallback_model": os.getenv("VERIPR_FALLBACK_MODEL") or "",
            "trajectdb_reachable": bool(tdb_status.get("reachable")),
            "trajectdb_url": tdb_status.get("url"),
            "trajectdb_sdk_installed": bool(tdb_status.get("sdk_installed")),
        }

    @app.get("/api/rules")
    def list_rules(request: Request, repo_id: str | None = Query(default=None)) -> dict[str, object]:
        owner_id = _principal_owner_id(request)
        target_repo: str | None = None
        if repo_id:
            repo_meta, _ = memory.list_repo_sessions(repo_id, limit=1, owner_id=owner_id)
            if repo_meta is not None:
                cand = Path(str(repo_meta["repo_path"]))
                if cand.is_dir():
                    target_repo = str(cand)
        return TeamRuleEngine(target_repo).describe_rules()

    @app.get("/api/memory/feedback")
    def list_memory_feedback(
        request: Request,
        repo_id: str | None = Query(default=None),
        decision: Literal["approved", "rejected", "applied"] | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, object]:
        owner_id = _principal_owner_id(request)
        target_repo: str | None = None
        if repo_id:
            repo_meta, _ = memory.list_repo_sessions(repo_id, limit=1, owner_id=owner_id)
            if repo_meta is not None:
                target_repo = str(repo_meta["repo_path"])
        items = memory.list_feedback(target_repo, decision=decision, limit=limit, owner_id=owner_id)
        return {"count": len(items), "items": items}

    @app.get("/api/trajectdb/status")
    def trajectdb_status(request: Request) -> dict[str, object]:
        st = VeriPRTrajectLayer(timeout=1.5).status()
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None or not principal.is_admin:
            return {
                "reachable": bool(st.get("reachable")),
                "sql_presets": [],
                "owned_traces": memory.recent_owned_traces(principal.user_id) if principal else [],
            }
        st["sql_presets"] = preset_sql_queries()
        return st

    @app.post("/api/trajectdb/start")
    def trajectdb_start(request: Request) -> dict[str, object]:
        _require_trajectdb_admin(request, "POST /api/trajectdb/start")
        if is_host_mutation_blocked():
            raise HTTPException(
                status_code=403,
                detail="Starting local TrajectDB processes is disabled on public deployments.",
            )
        res = VeriPRTrajectLayer(timeout=1.5).start_server()
        _invalidate_tdb_cache()
        if not res.get("ok"):
            raise HTTPException(status_code=503, detail=str(res.get("error") or "Failed to start TrajectDB"))
        return res

    @app.post("/api/trajectdb/sync")
    def trajectdb_sync(request: Request) -> dict[str, object]:
        principal = _require_trajectdb_admin(request, "POST /api/trajectdb/sync")
        layer = VeriPRTrajectLayer(timeout=2.5)
        st = layer.status()
        _invalidate_tdb_cache()
        if not st.get("reachable"):
            raise HTTPException(status_code=503, detail=st.get("error") or "TrajectDB server is offline")
        return layer.sync_all_runs(memory, owner_id=None if principal.is_admin else principal.user_id)

    def _trajectory_run(request: Request, run_id: str) -> ReviewRun:
        principal: AuthPrincipal = request.state.principal
        run = memory.get_run(run_id, owner_id=principal.user_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if not principal.is_admin and not memory.owns_trace(
            canonical_trace_id(run.trace_id, run.run_id), principal.user_id
        ):
            raise HTTPException(status_code=403, detail="Trace access denied.")
        return run

    @app.post("/api/trajectdb/query")
    def trajectdb_query(req: TrajectQueryRequest, request: Request) -> dict[str, object]:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        sql = req.sql
        if principal is None or not principal.is_admin:
            compiled = compile_owned_query(sql)
            if (
                principal is None or principal.auth_method == "device" or not compiled
                or not all(memory.owns_trace(tid, principal.user_id) for tid in compiled[1])
            ):
                raise HTTPException(status_code=403, detail="A supported query on exclusively owned traces is required.")
            sql = compiled[0]
        layer = VeriPRTrajectLayer(timeout=5.0)
        try:
            return layer.query_sql(sql)
        except Exception as exc:
            if not principal.is_admin:
                raise HTTPException(status_code=503, detail="Trace query unavailable.") from exc
            if isinstance(exc, ValueError):
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            msg = str(exc)
            status_code = 400 if "query parse" in msg.lower() or "trajectdb http 400" in msg.lower() else 503
            raise HTTPException(status_code=status_code, detail=msg) from exc

    @app.get("/api/trajectories/diff")
    def diff_trajectories(
        request: Request,
        base: str = Query(..., min_length=1),
        branch: str = Query(..., min_length=1),
    ) -> dict[str, object]:
        base_run = _trajectory_run(request, base)
        branch_run = _trajectory_run(request, branch)
        return VeriPRTrajectLayer(timeout=2.0).diff_trajectories(base_run, branch_run)

    @app.get("/api/trajectories/{run_id}/timeline")
    def trajectory_timeline(run_id: str, request: Request) -> dict[str, object]:
        run = _trajectory_run(request, run_id)
        return VeriPRTrajectLayer(timeout=2.0).get_timeline(
            run, memory, include_global=request.state.principal.is_admin
        )

    @app.get("/api/trajectories/{run_id}/cache")
    def trajectory_cache_analysis(run_id: str, request: Request) -> dict[str, object]:
        run = _trajectory_run(request, run_id)
        return VeriPRTrajectLayer(timeout=2.0).analyze_run_cache(run)

    @app.post("/api/trajectories/{run_id}/preset")
    def trajectory_owned_preset(
        run_id: str,
        req: OwnedTrajectoryPresetRequest,
        request: Request,
    ) -> dict[str, object]:
        run = _trajectory_run(request, run_id)
        layer = VeriPRTrajectLayer(timeout=3.0)
        try:
            return layer.run_owned_preset_query(run, req.preset_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/trajectories/{run_id}/branch")
    def branch_trajectory(run_id: str, req: BranchReviewRequest, request: Request) -> dict[str, object]:
        owner_id = _principal_owner_id(request)
        parent_run = _trajectory_run(request, run_id)
        try:
            safe_branch = sanitize_branch_name(req.branch_name) if req.branch_name else None
            layer = VeriPRTrajectLayer(timeout=3.0)
            agent = VeriPRAgent(model=req.model or parent_run.model, memory=memory, traject_layer=layer)
            branched = agent.branch_review(
                parent_run,
                from_step=req.from_step,
                branch_name=safe_branch,
                model=req.model,
                rule_preset=req.rule_preset,
                rule_override_text=req.rule_override_text,
                prompt_override=req.prompt_override,
                min_faithfulness=req.min_faithfulness,
                enable_fact_check=req.enable_fact_check,
                owner_id=owner_id,
            )
            diff = layer.diff_trajectories(parent_run, branched)
            return {"run": branched.model_dump(), "diff": diff}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/trajectories/{run_id}/branch/stream")
    async def branch_trajectory_stream(run_id: str, req: BranchReviewRequest, request: Request) -> StreamingResponse:
        owner_id = _principal_owner_id(request)
        parent_run = _trajectory_run(request, run_id)
        try:
            safe_branch = sanitize_branch_name(req.branch_name) if req.branch_name else None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        q: queue.Queue[tuple[str, Any]] = queue.Queue()
        stop = threading.Event()

        def _worker() -> None:
            try:
                layer = VeriPRTrajectLayer(timeout=3.0)
                agent = VeriPRAgent(model=req.model or parent_run.model, memory=memory, traject_layer=layer)
                branched = agent.branch_review(
                    parent_run,
                    from_step=req.from_step,
                    branch_name=safe_branch,
                    model=req.model,
                    rule_preset=req.rule_preset,
                    rule_override_text=req.rule_override_text,
                    prompt_override=req.prompt_override,
                    min_faithfulness=req.min_faithfulness,
                    enable_fact_check=req.enable_fact_check,
                    owner_id=owner_id,
                    on_event=lambda ev: q.put(("step", ev)),
                    should_stop=stop.is_set,
                )
                if not stop.is_set():
                    diff = layer.diff_trajectories(parent_run, branched)
                    q.put(("complete", {"run": json.loads(branched.model_dump_json()), "diff": diff}))
            except ReviewCancelled:
                pass
            except Exception as exc:
                if not stop.is_set():
                    q.put(("error", {"detail": str(exc)}))
            finally:
                q.put(("end", None))

        threading.Thread(target=_worker, daemon=True).start()

        async def _iter_sse():
            try:
                while True:
                    if await request.is_disconnected():
                        stop.set()
                        break
                    try:
                        kind, payload = q.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.05)
                        continue
                    if kind == "end":
                        break
                    yield f"event: {kind}\ndata: {json.dumps(payload)}\n\n"
            finally:
                stop.set()

        return StreamingResponse(_iter_sse(), media_type="text/event-stream")

    @app.post("/api/trajectories/counterfactual-demo")
    def counterfactual_demo(req: CounterfactualDemoRequest, request: Request) -> dict[str, object]:
        owner_id = _principal_owner_id(request)
        if req.run_id:
            _trajectory_run(request, req.run_id)
        try:
            return run_counterfactual_demo(
                memory,
                run_id=req.run_id,
                alt_model=req.alt_model,
                rule_preset=req.rule_preset,
                owner_id=owner_id,
                traject_layer=VeriPRTrajectLayer(timeout=3.0),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/benchmark")
    def benchmark_endpoint() -> dict[str, object]:
        return run_benchmark()

    @app.get("/api/benchmark/e2e")
    def benchmark_e2e_latest() -> dict[str, object]:
        return load_last_e2e_report()

    @app.get("/api/benchmark/public-prs")
    def benchmark_public_prs_latest() -> dict[str, object]:
        return load_public_pr_results()

    @app.post("/api/benchmark/e2e/run")
    def benchmark_e2e_run(model: str | None = Query(default=None)) -> dict[str, object]:
        if is_host_mutation_blocked():
            raise HTTPException(
                status_code=403,
                detail="Triggering live E2E benchmark runs is disabled on public deployments.",
            )
        try:
            res = run_e2e_benchmark(model=model, save_path=_DEFAULT_E2E_REPORT)
            res["available"] = True
            return res
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/gate/probe")
    def probe_gate(req: GateProbeRequest) -> dict[str, object]:
        """Run a live, in-memory 4-layer anti-hallucination verification probe against arbitrary code + claim."""
        started = time.perf_counter()
        rel_path = req.path.replace("\\", "/").lstrip("/") or "snippet.py"
        if ".." in rel_path.split("/") or rel_path.startswith("."):
            raise HTTPException(status_code=400, detail="Path must be a clean repository-relative path.")

        src_lines = req.source_code.splitlines()
        raw_diff = "\n".join(
            [
                f"diff --git a/{rel_path} b/{rel_path}",
                "new file mode 100644",
                "--- /dev/null",
                f"+++ b/{rel_path}",
                f"@@ -0,0 +1,{len(src_lines)} @@ probe",
                *[f"+{ln}" for ln in src_lines],
            ]
        )
        diff_files = parse_unified_diff(raw_diff)
        diff_files[0].new_content = req.source_code

        ledger = ObservationLedger()
        obs = ledger.record("inspect_diff_hunks", rel_path, f"Inspected {rel_path}", raw_diff)

        raw_cite = req.citation_id.strip().strip("[]")
        cites = [raw_cite] if raw_cite else []
        rule_name, _ = TeamRuleEngine().resolve_for_file(diff_files[0])
        finding = Finding(
            id="probe-001",
            path=rel_path,
            title=req.title.strip(),
            content=req.claim.strip(),
            category=req.category,
            severity=req.severity,
            rule_matched=rule_name,
            existing_code=req.existing_code,
            suggestion_code=req.suggestion_code,
            citations=cites,
        )

        # Layer 1: Observation Ledger citation check
        cites_ok, merged_cites, cite_reason = ledger.validate_citations(
            finding.citations, f"{finding.title} {finding.content}"
        )
        finding.citations = merged_cites

        # Layer 2: Deterministic quote anchor
        anchor = anchor_or_relocate(finding.existing_code, finding.path, diff_files)

        # Layer 3: Future AGI Turing + deterministic symbol & omission evaluation
        cite_ctx = ledger.context_for_citations(merged_cites if cites_ok else [])
        verdict = evaluate_finding(
            finding,
            diff_files[0],
            cite_ctx,
            anchor,
            citation_valid=cites_ok,
        )

        # Layer 4: Safe single-target unified patch validation
        patch_diff = ""
        patch_ok = True
        patch_detail = "No patch suggestion supplied (read-only finding)."
        if anchor.anchored and req.suggestion_code.strip():
            patch_diff = build_unified_patch(
                diff_files[0], anchor.start_line, anchor.end_line, req.suggestion_code
            )
            if patch_diff:
                patch_ok, patch_msg = validate_patch_targets(patch_diff, allowed_path=rel_path)
                patch_detail = (
                    f"Single-target unified patch verified for {rel_path}:{anchor.start_line}-{anchor.end_line}."
                    if patch_ok
                    else patch_msg
                )
            else:
                patch_ok = False
                patch_detail = "Could not build unified patch for anchored range."
        elif req.suggestion_code.strip():
            patch_ok = False
            patch_detail = "Patch generation skipped because quote anchor failed."

        if not anchor.anchored:
            overall_status = "quarantined_ungrounded"
            final_reason = anchor.reason
        elif not cites_ok:
            overall_status = "quarantined_citation"
            final_reason = cite_reason
        elif not verdict.passed:
            overall_status = "quarantined_eval"
            final_reason = "; ".join(verdict.reasons)
        elif not patch_ok:
            overall_status = "quarantined_patch"
            final_reason = patch_detail
        else:
            overall_status = "verified"
            final_reason = f"All gates passed at {anchor.resolved_path}:{anchor.start_line}-{anchor.end_line}."

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "overall_status": overall_status,
            "verified": overall_status == "verified",
            "final_reason": final_reason,
            "rule_matched": rule_name,
            "valid_obs_id": obs.obs_id,
            "duration_ms": duration_ms,
            "anchor": anchor.model_dump(),
            "eval_verdict": verdict.model_dump(),
            "patch_diff": patch_diff,
            "layers": [
                {
                    "id": "layer-1-ledger",
                    "name": "Layer 1 · Observation Ledger",
                    "passed": cites_ok,
                    "detail": cite_reason if not cites_ok else f"Verified citation {', '.join(f'[[{c}]]' for c in merged_cites)}",
                },
                {
                    "id": "layer-2-anchor",
                    "name": "Layer 2 · Verbatim Quote Anchor",
                    "passed": anchor.anchored,
                    "detail": (
                        f"Anchored at {anchor.resolved_path}:{anchor.start_line}-{anchor.end_line} ({anchor.anchor_side})"
                        if anchor.anchored
                        else anchor.reason
                    ),
                },
                {
                    "id": "layer-3-eval",
                    "name": f"Layer 3 · Future AGI Eval ({verdict.engine})",
                    "passed": verdict.passed,
                    "detail": (
                        f"faith={verdict.faithfulness_score:.2f}, grounded={verdict.groundedness_score:.2f} — {'; '.join(verdict.reasons)}"
                    ),
                },
                {
                    "id": "layer-4-patch",
                    "name": "Layer 4 · Safe Patch Containment",
                    "passed": patch_ok,
                    "detail": patch_detail,
                },
            ],
        }

    @app.get("/api/runs")
    def list_runs(request: Request) -> list[dict[str, object]]:
        return memory.list_runs(limit=100, owner_id=_principal_owner_id(request))

    @app.get("/api/repos")
    def list_repos(request: Request) -> list[dict[str, object]]:
        return memory.list_repos(limit=500, owner_id=_principal_owner_id(request))

    @app.get("/api/repos/{repo_id}/sessions")
    def list_repo_sessions(repo_id: str, request: Request) -> dict[str, object]:
        repo_meta, sessions = memory.list_repo_sessions(repo_id, owner_id=_principal_owner_id(request))
        if repo_meta is None:
            raise HTTPException(status_code=404, detail="Repository not found")
        return {"repo": repo_meta, "sessions": sessions}

    @app.get("/api/compare")
    def compare_runs(
        request: Request,
        before: str = Query(..., min_length=1),
        after: str = Query(..., min_length=1),
        scope: Literal["verified", "all"] = "verified",
    ) -> dict[str, object]:
        try:
            return build_compare_payload(memory, before, after, scope=scope, owner_id=_principal_owner_id(request))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/export", response_class=HTMLResponse)
    def export_run(run_id: str, request: Request) -> HTMLResponse:
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", run_id)
        return HTMLResponse(
            content=render_export_html(run, _STATIC_DIR),
            headers={"Content-Disposition": f'attachment; filename="veripr-{safe_name}.html"'},
        )

    @app.get("/api/runs/{run_id}/export.sarif")
    def export_run_sarif(run_id: str, request: Request) -> JSONResponse:
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", run_id)
        return JSONResponse(
            content=render_export_sarif(run),
            media_type="application/sarif+json",
            headers={"Content-Disposition": f'attachment; filename="veripr-{safe_name}.sarif"'},
        )

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, request: Request) -> ReviewRun:
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @app.get("/api/runs/{run_id}/findings/{finding_id}/line-diff")
    def finding_line_diff(run_id: str, finding_id: str, request: Request) -> list[dict[str, str]]:
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        return compute_line_diff(finding.existing_code, finding.suggestion_code)

    @app.post("/api/review/preview")
    def preview_review(req: ReviewRequest) -> dict[str, object]:
        try:
            resolved_dir, resolved_pr, is_remote = resolve_target_input(req.repo_path, pr_ref=req.pr_ref)
            _enforce_local_path_policy(resolved_dir, is_remote)
            if resolved_pr:
                files, label = fetch_github_pr_diff(resolved_pr)
            else:
                eff_mode = "auto" if (is_remote and req.mode in ("workspace", "staged")) else req.mode
                files, label = load_git_diff(
                    resolved_dir,
                    mode=eff_mode,  # type: ignore[arg-type]
                    base_ref=req.base_ref,
                    head_ref=req.head_ref,
                    commit=req.commit,
                    include_paths=req.include_paths,
                    exclude_globs=req.exclude_globs,
                    max_files=req.max_files,
                )
            return {
                "repo_path": str(resolved_dir),
                "target_label": label,
                "files_count": len(files),
                "files": [
                    {
                        "path": df.display_path,
                        "status": df.status,
                        "hunks": len(df.hunks),
                    }
                    for df in files
                ],
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/review")
    def start_review(req: ReviewRequest, request: Request) -> ReviewRun:
        owner_id = _principal_owner_id(request)
        try:
            resolved_dir, resolved_pr, is_remote = resolve_target_input(req.repo_path, pr_ref=req.pr_ref)
            _enforce_local_path_policy(resolved_dir, is_remote)
            eff_mode = "auto" if (is_remote and req.mode in ("workspace", "staged")) else req.mode
            agent = VeriPRAgent(model=req.model, memory=memory)
            return agent.review_repository(
                str(resolved_dir),
                mode=eff_mode,
                base_ref=req.base_ref,
                head_ref=req.head_ref,
                commit=req.commit,
                pr_ref=resolved_pr,
                include_paths=req.include_paths,
                exclude_globs=req.exclude_globs,
                max_files=req.max_files,
                owner_id=owner_id,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/review/stream")
    async def stream_review(req: ReviewRequest, request: Request) -> StreamingResponse:
        owner_id = _principal_owner_id(request)
        try:
            resolved_dir, resolved_pr, is_remote = resolve_target_input(req.repo_path, pr_ref=req.pr_ref)
            _enforce_local_path_policy(resolved_dir, is_remote)
            eff_mode = "auto" if (is_remote and req.mode in ("workspace", "staged")) else req.mode
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        q: queue.Queue[tuple[str, Any]] = queue.Queue()
        stop = threading.Event()

        def _worker() -> None:
            try:
                agent = VeriPRAgent(model=req.model, memory=memory)
                run = agent.review_repository(
                    str(resolved_dir),
                    mode=eff_mode,
                    base_ref=req.base_ref,
                    head_ref=req.head_ref,
                    commit=req.commit,
                    pr_ref=resolved_pr,
                    include_paths=req.include_paths,
                    exclude_globs=req.exclude_globs,
                    max_files=req.max_files,
                    owner_id=owner_id,
                    on_event=lambda ev: q.put(("step", ev)),
                    should_stop=stop.is_set,
                )
                if not stop.is_set():
                    q.put(("complete", json.loads(run.model_dump_json())))
            except ReviewCancelled:
                pass
            except Exception as exc:
                if not stop.is_set():
                    q.put(("error", {"detail": str(exc)}))
            finally:
                q.put(("end", None))

        threading.Thread(target=_worker, daemon=True).start()

        async def _iter_sse():
            try:
                while True:
                    if await request.is_disconnected():
                        stop.set()
                        break
                    try:
                        kind, payload = q.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.05)
                        continue
                    if kind == "end":
                        break
                    yield f"event: {kind}\ndata: {json.dumps(payload)}\n\n"
            finally:
                stop.set()

        return StreamingResponse(_iter_sse(), media_type="text/event-stream")

    @app.post("/api/runs/{run_id}/findings/{finding_id}/verify-sandbox")
    def verify_sandbox(run_id: str, finding_id: str, request: Request) -> dict[str, object]:
        if is_sandbox_disabled_on_public_deploy():
            raise HTTPException(
                status_code=403,
                detail="Sandbox patch execution is disabled on public deployments; patch remains unverified.",
            )
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        result = verify_patch_in_sandbox(run.repo_path, finding)
        finding.sandbox_verification = result
        memory.save_run(run)
        VeriPRTrajectLayer(timeout=1.5).record_sandbox_event(run, finding)
        return {"ok": result.ok, "result": result.model_dump(), "run": run.model_dump()}

    @app.post("/api/runs/{run_id}/findings/{finding_id}/approval-challenge")
    def create_finding_approval_challenge(run_id: str, finding_id: str, request: Request) -> dict[str, object]:
        principal, ui_source, channel_id, require_webauthn_only = _require_trusted_ui_approval_channel(request)
        owner_id = principal.user_id
        run = memory.get_run(run_id, owner_id=owner_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        if finding.status != "verified":
            raise HTTPException(status_code=409, detail=f"Cannot approve finding with status={finding.status}.")
        if require_webauthn_only:
            creds = memory.list_approval_credentials(owner_id, kind="webauthn")
            if not creds:
                raise HTTPException(
                    status_code=403,
                    detail="API-key sessions cannot independently approve patches. Enroll a WebAuthn passkey (UV=1) first.",
                )
        else:
            creds = [
                c
                for c in memory.list_approval_credentials(owner_id)
                if c["kind"] == "webauthn" or not c.get("device_id") or c.get("device_id") == channel_id
            ]
            if not creds:
                raise HTTPException(
                    status_code=403,
                    detail="No trusted step-up approval credential enrolled; register a WebAuthn passkey or protected device approval key first.",
                )
        rp_id, _ = _allowed_webauthn_rp_and_origins(request)
        patch_hash = compute_patch_hash(finding)
        challenge = memory.create_approval_challenge(
            owner_id=owner_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=patch_hash,
            ui_source=ui_source,
            channel_id=channel_id,
            allowed_credentials=creds,
            rp_id=rp_id,
        )
        return {
            **challenge,
            "run_id": run_id,
            "finding_id": finding_id,
            "path": finding.anchor.resolved_path or finding.path,
            "title": finding.title,
            "patch_diff": finding.patch_diff,
            "require_webauthn_only": require_webauthn_only,
        }

    @app.post("/api/runs/{run_id}/findings/{finding_id}/decision")
    def decide_finding(run_id: str, finding_id: str, req: DecisionRequest, request: Request) -> dict[str, object]:
        owner_id = _principal_owner_id(request)
        run = memory.get_run(run_id, owner_id=owner_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        from datetime import datetime, timezone

        if req.decision == "rejected":
            finding.human_decision = "rejected"
            finding.human_decision_source = "none"
            finding.human_decision_actor = owner_id
            finding.human_decision_at = datetime.now(timezone.utc).isoformat()
            finding.human_decision_reason = req.reason
            finding.approved_patch_hash = ""
            finding.approval_credential_id = ""
            finding.approval_proof_type = ""
            memory.record_feedback(
                repo_path=run.repo_path,
                path=finding.path,
                title=finding.title,
                existing_code=finding.existing_code,
                decision="rejected",
                rule_matched=finding.rule_matched,
                reason=req.reason,
                owner_id=owner_id,
            )
            memory.save_run(run)
            VeriPRTrajectLayer(timeout=1.5).record_feedback_event(run, finding, "rejected", req.reason)
            return run.model_dump()

        principal, ui_source, channel_id, require_webauthn_only = _require_trusted_ui_approval_channel(request)
        if finding.status != "verified":
            raise HTTPException(status_code=409, detail=f"Cannot approve finding with status={finding.status}.")
        if not req.challenge_id.strip() or not req.patch_hash.strip() or req.approval_proof is None:
            raise HTTPException(
                status_code=400,
                detail="Approval requires challenge_id, exact patch_hash, and a cryptographic approval_proof (WebAuthn or protected device key).",
            )
        current_hash = compute_patch_hash(finding)
        if req.patch_hash.strip() != current_hash:
            raise HTTPException(status_code=409, detail="Patch hash mismatch; patch changed after challenge creation.")
        _, allowed_origins = _allowed_webauthn_rp_and_origins(request)
        auth_obj, auth_err = memory.confirm_approval_challenge(
            req.challenge_id,
            owner_id=principal.user_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=current_hash,
            channel_id=channel_id,
            actor=principal.user_id,
            proof=req.approval_proof.model_dump(),
            allowed_origins=allowed_origins,
            require_webauthn_only=require_webauthn_only,
            device_id=channel_id if principal.auth_method == "desktop" else "",
        )
        if auth_err or auth_obj is None:
            raise HTTPException(status_code=409, detail=auth_err or "Approval challenge rejected.")
        finding.human_decision = "approved"
        finding.human_decision_source = ui_source
        finding.human_decision_actor = principal.user_id
        finding.human_decision_at = datetime.now(timezone.utc).isoformat()
        finding.human_decision_reason = req.reason
        finding.approved_patch_hash = current_hash
        finding.approval_credential_id = auth_obj["credential_id"]
        finding.approval_proof_type = auth_obj["proof_type"]
        memory.record_feedback(
            repo_path=run.repo_path,
            path=finding.path,
            title=finding.title,
            existing_code=finding.existing_code,
            decision="approved",
            rule_matched=finding.rule_matched,
            reason=req.reason,
            owner_id=principal.user_id,
        )
        memory.save_run(run)
        VeriPRTrajectLayer(timeout=1.5).record_feedback_event(run, finding, "approved", req.reason)
        payload = run.model_dump()
        payload["approval_token"] = auth_obj["approval_token"]
        payload["approval_expires_at"] = auth_obj["expires_at"]
        payload["approved_patch_hash"] = current_hash
        payload["approval_proof_type"] = auth_obj["proof_type"]
        payload["approval_credential_id"] = auth_obj["credential_id"]
        return payload

    @app.post("/api/runs/{run_id}/findings/{finding_id}/apply")
    def apply_patch(
        run_id: str,
        finding_id: str,
        request: Request,
        req: ApplyPatchRequest | None = None,
    ) -> dict[str, object]:
        if is_host_mutation_blocked():
            raise HTTPException(
                status_code=403,
                detail="Applying patches to host repositories is disabled on public deployments.",
            )
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        owner_id = _principal_owner_id(request)
        run = memory.get_run(run_id, owner_id=owner_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        allow_override = bool(req.allow_unverified_override) if req is not None else False
        override_reason = (req.override_reason if req is not None else "").strip()
        approval_token = (req.approval_token if req is not None else "").strip()
        if allow_override and is_public_deployment():
            raise HTTPException(
                status_code=403,
                detail="Unverified patch overrides are forbidden on public deployments.",
            )
        ok, msg = apply_approved_patch(
            run.repo_path,
            finding,
            allow_unverified_override=allow_override,
            override_reason=override_reason,
            override_actor=owner_id,
            require_trusted_approval_source=True,
            approval_token=approval_token,
            channel_id=channel_id_for_principal(principal),
            memory=memory,
            owner_id=owner_id,
            run_id=run_id,
            require_authorization=True,
        )
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        finding.human_decision = "applied"
        memory.record_feedback(
            repo_path=run.repo_path,
            path=finding.path,
            title=finding.title,
            existing_code=finding.existing_code,
            decision="applied",
            rule_matched=finding.rule_matched,
            reason=msg,
            owner_id=owner_id,
        )
        memory.save_run(run)
        VeriPRTrajectLayer(timeout=1.5).record_feedback_event(run, finding, "applied", msg)
        return {"ok": True, "message": msg, "run": run.model_dump()}

    @app.post("/api/runs/{run_id}/post-github")
    def post_pr(run_id: str, req: PostPRRequest, request: Request) -> dict[str, object]:
        if is_host_mutation_blocked():
            raise HTTPException(
                status_code=403,
                detail="Posting GitHub PR comments is disabled on public deployments.",
            )
        run = memory.get_run(run_id, owner_id=_principal_owner_id(request))
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        ok, msg = post_github_pr_comment(req.pr_ref, run.findings)
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.api_route("/api/v1/{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def proxy_trajectdb_v1(subpath: str, request: Request):
        clean_sub = subpath.strip("/")
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal and not principal.is_admin and request.method == "POST" and clean_sub == "query":
            # Execute only the reconstructed query via the SDK. Do not forward raw JSON or URL options.
            try:
                payload = await request.json()
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
            if not isinstance(payload, dict) or set(payload) not in ({"query"}, {"sql"}) or request.query_params:
                raise HTTPException(status_code=403, detail="Expected a single trace query.")
            sql = next(iter(payload.values()))
            if not isinstance(sql, str) or not sql:
                raise HTTPException(status_code=400, detail="Expected SQL text.")
            return await asyncio.to_thread(trajectdb_query, TrajectQueryRequest(sql=sql), request)
        match = _OWNER_TRACE_RE.fullmatch(clean_sub)
        owns = bool(
            request.method == "GET"
            and principal is not None
            and principal.auth_method != "device"
            and match
            and not request.query_params
            and memory.owns_trace(match.group(1), principal.user_id)
        )
        if not owns:
            _require_trajectdb_admin(request, f"{request.method.upper()} /api/v1/{clean_sub}")
        if ".." in clean_sub.split("/"):
            raise HTTPException(status_code=403, detail="Path traversal is forbidden.")

        method = request.method.upper()
        if method == "GET":
            if clean_sub not in _OBS_GET_EXACT and not _OBS_GET_TRACE_RE.match(clean_sub):
                raise HTTPException(status_code=403, detail=f"Endpoint GET /api/v1/{clean_sub} is not exposed by VeriPR Observatory proxy.")
        elif method == "POST":
            if clean_sub == "query":
                raw_body = await request.body()
                try:
                    payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                except Exception as exc:
                    raise HTTPException(status_code=400, detail="Invalid JSON payload for /api/v1/query.") from exc
                sql_text = str(payload.get("query") or payload.get("sql") or "")
                ok_sql, sql_msg = validate_readonly_sql(sql_text)
                if not ok_sql:
                    raise HTTPException(status_code=400, detail=sql_msg)
            elif clean_sub == "admin/compact":
                host_header = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
                is_local = host_header in _LOCAL_LOOPBACK_HOSTS and not _is_cloud_restricted()
                if not is_local and os.getenv("VERIPR_ALLOW_ADMIN_PROXY") != "1":
                    raise HTTPException(
                        status_code=403,
                        detail="Compaction requires local Observatory mode or VERIPR_ALLOW_ADMIN_PROXY=1.",
                    )
            elif clean_sub not in _OBS_POST_EXACT and not _OBS_POST_REPLAY_RE.match(clean_sub):
                raise HTTPException(status_code=403, detail=f"Endpoint POST /api/v1/{clean_sub} is not exposed by VeriPR Observatory proxy.")
        else:
            raise HTTPException(status_code=403, detail=f"HTTP {method} is not allowed on /api/v1/{clean_sub}.")

        return await forward_trajectdb_request(request, default_trajectdb_url(), f"/api/v1/{clean_sub}")

    def _require_scope(request: Request, scope: str) -> AuthPrincipal:
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        if principal.auth_method == "device" and scope not in principal.scopes:
            raise HTTPException(status_code=403, detail=f"Device token missing required scope: {scope}")
        return principal

    def _require_local_desktop(request: Request) -> None:
        if is_public_deployment():
            raise HTTPException(
                status_code=403,
                detail="Desktop setup endpoints are disabled on public cloud deployments.",
            )
        principal: AuthPrincipal | None = getattr(request.state, "principal", None)
        if principal is not None and principal.auth_method == "device":
            raise HTTPException(
                status_code=403,
                detail="Device tokens cannot modify local desktop setup or secrets.",
            )

    @app.post("/api/cloud/pairing/start")
    def cloud_pairing_start(req: PairingStartRequest, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "devices:read")
        if principal.auth_method == "device":
            raise HTTPException(status_code=403, detail="Paired devices cannot mint new pairing codes.")
        cloud_url = str(request.base_url).rstrip("/")
        resp = control_plane.create_pairing_session(
            owner_id=principal.user_id,
            device_name=req.device_name,
            platform=req.platform,
            requested_scopes=req.requested_scopes,
            ttl_seconds=req.ttl_seconds,
            cloud_url=cloud_url,
        )
        return resp.model_dump()

    @app.post("/api/cloud/pairing/complete")
    def cloud_pairing_complete(req: PairingCompleteRequest, request: Request) -> dict[str, object]:
        cloud_url = str(request.base_url).rstrip("/")
        try:
            resp = control_plane.complete_pairing(
                pairing_code=req.pairing_code,
                pairing_id=req.pairing_id,
                capabilities=req.capabilities,
                allowed_repos=req.allowed_repos,
                cloud_url=cloud_url,
                approval_public_key_pem=req.approval_public_key_pem,
                approval_key_algorithm=req.approval_key_algorithm,
                approval_require_biometric=req.approval_require_biometric,
                approval_key_label=req.approval_key_label,
            )
            return resp.model_dump()
        except ValueError as exc:
            global_lim = _int_env("VERIPR_RATE_LIMIT_PAIRING_GLOBAL", 30)
            allowed, _, retry_after = persistent_limiter.check("global:pairing_fail", "pairing_fail", global_lim, 60.0)
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail=f"Global pairing failure rate limit exceeded. Retry after {retry_after}s.",
                    headers={"Retry-After": str(retry_after)},
                ) from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cloud/devices")
    def cloud_list_devices(request: Request) -> list[dict[str, object]]:
        principal = _require_scope(request, "devices:read")
        online = device_hub.online_device_ids(principal.user_id)
        return [d.model_dump() for d in control_plane.list_devices(principal.user_id, online_ids=online)]

    @app.delete("/api/cloud/devices/{device_id}")
    async def cloud_revoke_device(device_id: str, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "devices:read")
        if principal.auth_method == "device":
            raise HTTPException(status_code=403, detail="Paired devices cannot revoke devices.")
        revoked = control_plane.revoke_device(device_id, principal.user_id)
        if not revoked:
            raise HTTPException(status_code=404, detail="Device not found or already revoked.")
        failed_jobs = control_plane.fail_jobs_for_revoked_device(principal.user_id, device_id)
        await device_hub.disconnect_device(principal.user_id, device_id)
        for fj in failed_jobs:
            await device_hub.broadcast_to_owner(principal.user_id, {"type": "job_update", "job": fj.model_dump()})
        await device_hub.broadcast_to_owner(
            principal.user_id,
            {"type": "device_update", "device_id": device_id, "revoked": True},
        )
        return {"ok": True, "device_id": device_id, "failed_jobs": len(failed_jobs)}

    @app.post("/api/cloud/jobs")
    async def cloud_create_job(req: JobCreateRequest, request: Request) -> dict[str, object]:
        import hashlib as _hashlib
        import uuid as _uuid

        principal = _require_scope(request, "jobs:create")
        owner_id = principal.user_id

        if req.job_type == "apply_patch" and principal.auth_method == "device" and "runs:apply" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Device token missing required scope: runs:apply")
        if req.job_type == "decision" and req.decision == "approved":
            raise HTTPException(
                status_code=403,
                detail="Approved decision jobs cannot be queued directly via /api/cloud/jobs; use /api/cloud/runs/{run_id}/findings/{finding_id}/decision with cryptographic step-up proof.",
            )
        if req.job_type == "decision" and principal.auth_method == "device" and "runs:decide" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Device token missing required scope: runs:decide")

        idem_key = (req.idempotency_key or request.headers.get("idempotency-key") or "").strip()[:128]
        fp_src = json.dumps(
            {
                "job_type": req.job_type,
                "execution_target": req.execution_target,
                "target_device_id": req.target_device_id or "",
                "repo_path": req.repo_path or "",
                "pr_ref": req.pr_ref or "",
                "mode": req.mode,
                "run_id": req.run_id or "",
                "finding_id": req.finding_id or "",
                "decision": req.decision or "",
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        req_fp = _hashlib.sha256(fp_src).hexdigest()
        if idem_key:
            existing_job, idem_err = control_plane.find_idempotent_job(owner_id, idem_key, req_fp)
            if idem_err:
                raise HTTPException(status_code=409, detail=idem_err)
            if existing_job is not None:
                return existing_job.model_dump()

        payload: dict[str, Any] = {
            "repo_path": req.repo_path,
            "pr_ref": req.pr_ref,
            "mode": req.mode,
            "model": req.model,
            "run_id": req.run_id,
            "finding_id": req.finding_id,
            "decision": req.decision,
            "reason": req.reason,
        }

        if req.execution_target == "remote_worker" or req.job_type == "review_remote_pr":
            if req.job_type != "review_remote_pr":
                raise HTTPException(status_code=400, detail="Remote worker supports only job_type='review_remote_pr'.")
            try:
                norm_pr = validate_remote_pr_ref(req.pr_ref or req.repo_path or "")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            payload["pr_ref"] = norm_pr
            job, create_err = control_plane.create_job_with_reservation(
                job_id=f"job-{_uuid.uuid4().hex[:12]}",
                owner_id=owner_id,
                job_type="review_remote_pr",
                execution_target="remote_worker",
                target_device_id=None,
                payload=payload,
                idempotency_key=idem_key,
                request_fingerprint=req_fp,
            )
            if create_err or job is None:
                raise HTTPException(status_code=409, detail=create_err or "Failed to create remote job.")

            if os.getenv("VERIPR_SYNC_REMOTE_WORKER") == "1":
                remote_worker.run_once()
            else:
                remote_worker.wake()
            fresh = control_plane.get_job(job.job_id, owner_id) or job
            return fresh.model_dump()

        # Unified validation for BOTH explicit and automatic target-device selection
        online_ids = device_hub.online_device_ids(owner_id)
        target_dev, dev_status, dev_err = control_plane.resolve_target_device(
            owner_id,
            target_device_id=req.target_device_id,
            online_ids=online_ids,
            require_scope="worker:execute",
        )
        if target_dev is None:
            raise HTTPException(status_code=dev_status, detail=dev_err)

        job_id = f"job-{_uuid.uuid4().hex[:12]}"
        reserved_auth_id = ""
        apply_run_id = ""
        apply_finding_id = ""

        if req.job_type == "apply_patch":
            if not req.run_id or not req.finding_id:
                raise HTTPException(status_code=400, detail="apply_patch requires run_id and finding_id.")
            synced_run = control_plane.get_synced_run(req.run_id, owner_id)
            if synced_run is None:
                raise HTTPException(status_code=404, detail="Synced run not found for apply_patch.")
            if synced_run.device_id and synced_run.device_id != "remote-worker" and synced_run.device_id != target_dev.device_id:
                raise HTTPException(
                    status_code=403,
                    detail="Target desktop device does not match the device owning this synced run.",
                )
            target_f = next((f for f in synced_run.findings if f.id == req.finding_id), None)
            if target_f is None:
                raise HTTPException(status_code=404, detail="Finding not found in synced run.")
            if target_f.status != "verified":
                raise HTTPException(status_code=409, detail=f"Cannot apply finding with status={target_f.status}.")
            if target_f.human_decision == "applied":
                raise HTTPException(status_code=409, detail="Patch has already been applied for this finding.")
            if control_plane.has_active_or_completed_apply_job(owner_id, req.run_id, req.finding_id) is not None:
                raise HTTPException(status_code=409, detail="An apply_patch job for this run/finding is already active or completed.")

            patch_hash = compute_finding_patch_hash(target_f.path, target_f.patch_diff)
            # Step 1: Reserve (do NOT consume yet!) bound to owner, run, finding, exact patch_hash, and channel_id.
            auth_obj, auth_err = control_plane.reserve_patch_authorization(
                req.approval_token,
                owner_id=owner_id,
                run_id=req.run_id,
                finding_id=req.finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id_for_principal(principal),
                job_id=job_id,
            )
            if auth_err or auth_obj is None:
                raise HTTPException(status_code=409, detail=auth_err or "Approval authorization rejected.")
            reserved_auth_id = auth_obj["auth_id"]
            apply_run_id = req.run_id
            apply_finding_id = req.finding_id
            payload["approved_patch_hash"] = patch_hash
            payload["approval_auth_id"] = reserved_auth_id

        # Step 2: Durably insert job (automatically releases reservation if insert fails / conflicts).
        job, create_err = control_plane.create_job_with_reservation(
            job_id=job_id,
            owner_id=owner_id,
            job_type=req.job_type,
            execution_target="local_desktop",
            target_device_id=target_dev.device_id,
            payload=payload,
            idempotency_key=idem_key,
            request_fingerprint=req_fp,
            apply_run_id=apply_run_id,
            apply_finding_id=apply_finding_id,
            approval_auth_id=reserved_auth_id,
        )
        if create_err or job is None:
            if reserved_auth_id:
                control_plane.release_patch_authorization(reserved_auth_id, job_id)
            raise HTTPException(status_code=409, detail=create_err or "Failed to create job.")
        if job.job_id != job_id:
            # Returned existing idempotent job; reservation was already released inside create_job_with_reservation.
            return job.model_dump()

        # Step 3: Dispatch to online target device; commit reservation ONLY after dispatch succeeds.
        dispatched_job, d_tok = control_plane.mark_job_dispatched(job.job_id, owner_id, target_dev.device_id)
        if dispatched_job is None:
            if reserved_auth_id:
                control_plane.abort_undispatched_job_and_release(
                    job.job_id, owner_id, reserved_auth_id, "Failed to mark job dispatched."
                )
            raise HTTPException(status_code=409, detail="Failed to transition job to dispatched state.")
        sent = await device_hub.dispatch_frame(
            owner_id,
            target_dev.device_id,
            {
                "type": "job_dispatch",
                "job_id": dispatched_job.job_id,
                "job_type": dispatched_job.job_type,
                "attempt": dispatched_job.attempt_count,
                "dispatch_token": d_tok,
                "payload": payload,
            },
        )
        if sent:
            if reserved_auth_id:
                control_plane.commit_patch_authorization(reserved_auth_id, job.job_id)
            job = dispatched_job
            await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": job.model_dump()})
            return job.model_dump()

        # Dispatch failed: release reservation cleanly & mark job failed (never lose authorization or strand job).
        if reserved_auth_id:
            aborted = control_plane.abort_undispatched_job_and_release(
                job.job_id,
                owner_id,
                reserved_auth_id,
                "Target desktop socket closed during dispatch; approval reservation released for retry.",
            )
            if aborted is not None:
                await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": aborted.model_dump()})
            raise HTTPException(
                status_code=503,
                detail="Target desktop disconnected during dispatch; your approval authorization was released and can be retried.",
            )
        requeued = control_plane.requeue_interrupted_jobs_for_device(
            owner_id, target_dev.device_id, reason="Desktop socket closed during dispatch."
        )
        job = next((r for r in requeued if r.job_id == job.job_id), job)
        return job.model_dump()

    @app.get("/api/cloud/jobs")
    def cloud_list_jobs(request: Request) -> list[dict[str, object]]:
        principal = _require_scope(request, "jobs:read")
        return [j.model_dump() for j in control_plane.list_jobs(principal.user_id)]

    @app.get("/api/cloud/jobs/{job_id}")
    def cloud_get_job(job_id: str, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "jobs:read")
        job = control_plane.get_job(job_id, principal.user_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.model_dump()

    @app.post("/api/cloud/jobs/{job_id}/cancel")
    async def cloud_cancel_job(job_id: str, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "jobs:create")
        job = control_plane.cancel_job(job_id, principal.user_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.target_device_id:
            await device_hub.dispatch_frame(
                principal.user_id,
                job.target_device_id,
                {"type": "job_cancel", "job_id": job.job_id},
            )
        await device_hub.broadcast_to_owner(principal.user_id, {"type": "job_update", "job": job.model_dump()})
        return job.model_dump()

    @app.get("/api/cloud/runs")
    def cloud_list_runs(request: Request) -> list[dict[str, object]]:
        principal = _require_scope(request, "runs:read")
        return [r.model_dump() for r in control_plane.list_synced_runs(principal.user_id)]

    @app.get("/api/cloud/runs/{run_id}")
    def cloud_get_run(run_id: str, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "runs:read")
        run = control_plane.get_synced_run(run_id, principal.user_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Synced run not found")
        return run.model_dump()

    @app.get("/api/cloud/approval-credentials")
    def cloud_list_approval_credentials(request: Request) -> dict[str, object]:
        principal = _require_scope(request, "runs:read")
        dev_filter = principal.device_id if principal.auth_method == "device" else None
        creds = control_plane.list_approval_credentials(principal.user_id, device_id=dev_filter)
        return {"count": len(creds), "credentials": creds}

    @app.post("/api/cloud/approval-credentials/webauthn/register/options")
    def cloud_webauthn_reg_options(req: WebAuthnRegOptionsRequest, request: Request) -> dict[str, object]:
        principal, tok_id = _require_webauthn_enrollment_authority(request, req.enrollment_token, cloud=True)
        rp_id, _ = _allowed_webauthn_rp_and_origins(request)
        return control_plane.create_webauthn_registration_challenge(
            owner_id=principal.user_id,
            rp_id=rp_id,
            enrollment_token_id=tok_id,
            label=req.label,
        )

    @app.post("/api/cloud/approval-credentials/webauthn/register/verify")
    def cloud_webauthn_reg_verify(req: WebAuthnRegVerifyRequest, request: Request) -> dict[str, object]:
        principal, _ = _require_webauthn_enrollment_authority(request, req.enrollment_token, cloud=True)
        chal, err = control_plane.consume_webauthn_registration_challenge(
            req.challenge_id, principal.user_id, req.enrollment_token
        )
        if err or chal is None:
            raise HTTPException(status_code=409, detail=err or "Invalid registration challenge.")
        _, allowed_origins = _allowed_webauthn_rp_and_origins(request)
        try:
            verified = verify_webauthn_registration(
                client_data_json_b64=req.client_data_json_b64,
                expected_challenge_b64url=chal["challenge"],
                expected_rp_id=chal["rp_id"],
                allowed_origins=allowed_origins,
                attestation_object_b64=req.attestation_object_b64,
                credential_id_b64=req.credential_id_b64,
            )
            cred = control_plane.register_approval_credential(
                credential_id=verified["credential_id"],
                owner_id=principal.user_id,
                kind="webauthn",
                public_key_pem=verified["public_key_pem"],
                algorithm=verified["algorithm"],
                label=req.label or chal["label"] or "Cloud Passkey",
                rp_id=verified["rp_id"],
                sign_count=verified["sign_count"],
                attestation_format=verified["attestation_format"],
                hardware_attestation_verified=verified["hardware_attestation_verified"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "credential": cred}

    @app.post("/api/cloud/runs/{run_id}/findings/{finding_id}/approval-challenge")
    def cloud_create_approval_challenge(run_id: str, finding_id: str, request: Request) -> dict[str, object]:
        principal, channel_id, require_webauthn_only = _require_trusted_cloud_approval_channel(request)
        run = control_plane.get_synced_run(run_id, principal.user_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Synced run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        if finding.status != "verified":
            raise HTTPException(status_code=409, detail=f"Cannot approve finding with status={finding.status}.")
        if require_webauthn_only:
            creds = control_plane.list_approval_credentials(principal.user_id, kind="webauthn")
            if not creds:
                raise HTTPException(
                    status_code=403,
                    detail="API-key sessions cannot independently approve patches. Enroll a WebAuthn passkey (UV=1) first.",
                )
        elif principal.auth_method == "device":
            creds = control_plane.list_approval_credentials(
                principal.user_id, kind="device_key", device_id=principal.device_id or ""
            )
            if not creds:
                raise HTTPException(
                    status_code=403,
                    detail="Paired device runs:decide scope alone cannot prove human presence. Pair this device with a hardware/biometric approval key first.",
                )
        else:
            creds = control_plane.list_approval_credentials(principal.user_id)
            if not creds:
                raise HTTPException(
                    status_code=403,
                    detail="No trusted step-up approval credential enrolled; register a WebAuthn passkey first.",
                )
        rp_id, _ = _allowed_webauthn_rp_and_origins(request)
        patch_hash = compute_finding_patch_hash(finding.path, finding.patch_diff)
        challenge = control_plane.create_approval_challenge(
            owner_id=principal.user_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=patch_hash,
            channel_id=channel_id,
            allowed_credentials=creds,
            rp_id=rp_id,
        )
        return {
            **challenge,
            "run_id": run_id,
            "finding_id": finding_id,
            "path": finding.path,
            "title": finding.title,
            "patch_diff": finding.patch_diff,
            "require_webauthn_only": require_webauthn_only,
        }

    @app.post("/api/cloud/runs/{run_id}/findings/{finding_id}/decision")
    async def cloud_decide_finding(
        run_id: str, finding_id: str, req: DecisionRequest, request: Request
    ) -> dict[str, object]:
        principal = _require_scope(request, "runs:decide")
        run = control_plane.get_synced_run(run_id, principal.user_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Synced run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")

        dispatch_extra: dict[str, str] = {}
        auth_response: dict[str, str] = {}
        if req.decision == "approved":
            principal, channel_id, require_webauthn_only = _require_trusted_cloud_approval_channel(request)
            if finding.status != "verified":
                raise HTTPException(status_code=409, detail=f"Cannot approve finding with status={finding.status}.")
            if not req.challenge_id.strip() or not req.patch_hash.strip() or req.approval_proof is None:
                raise HTTPException(
                    status_code=400,
                    detail="Cloud approval requires challenge_id, exact patch_hash, and a cryptographic approval_proof.",
                )
            patch_hash = compute_finding_patch_hash(finding.path, finding.patch_diff)
            if req.patch_hash.strip() != patch_hash:
                raise HTTPException(status_code=409, detail="Patch hash mismatch; patch changed after challenge creation.")
            _, allowed_origins = _allowed_webauthn_rp_and_origins(request)
            auth_obj, auth_err = control_plane.confirm_approval_challenge(
                req.challenge_id,
                owner_id=principal.user_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
                actor=principal.user_id,
                proof=req.approval_proof.model_dump(),
                allowed_origins=allowed_origins,
                require_webauthn_only=require_webauthn_only,
                device_id=(principal.device_id or "") if principal.auth_method == "device" else "",
            )
            if auth_err or auth_obj is None:
                raise HTTPException(status_code=409, detail=auth_err or "Cloud approval challenge rejected.")
            dispatch_extra = {
                "approved_patch_hash": patch_hash,
                "approval_auth_id": auth_obj["auth_id"],
                "approval_proof_type": auth_obj["proof_type"],
                "approval_credential_id": auth_obj["credential_id"],
            }
            auth_response = {
                "approval_token": auth_obj["approval_token"],
                "approval_expires_at": auth_obj["expires_at"],
                "approved_patch_hash": patch_hash,
                "approval_proof_type": auth_obj["proof_type"],
                "approval_credential_id": auth_obj["credential_id"],
            }

        updated = control_plane.update_synced_finding_decision(run_id, finding_id, principal.user_id, req.decision)
        if updated is None:
            raise HTTPException(status_code=404, detail="Synced run or finding not found")
        if updated.device_id and updated.device_id != "remote-worker":
            job = control_plane.create_job(
                owner_id=principal.user_id,
                job_type="decision",
                execution_target="local_desktop",
                target_device_id=updated.device_id,
                payload={
                    "run_id": run_id,
                    "finding_id": finding_id,
                    "decision": req.decision,
                    "reason": req.reason,
                    **dispatch_extra,
                },
            )
            if device_hub.is_device_online(principal.user_id, updated.device_id):
                dispatched_job, d_tok = control_plane.mark_job_dispatched(job.job_id, principal.user_id, updated.device_id)
                if dispatched_job is not None:
                    sent = await device_hub.dispatch_frame(
                        principal.user_id,
                        updated.device_id,
                        {
                            "type": "job_dispatch",
                            "job_id": dispatched_job.job_id,
                            "job_type": "decision",
                            "attempt": dispatched_job.attempt_count,
                            "dispatch_token": d_tok,
                            "payload": dispatched_job.payload,
                        },
                    )
                    if sent:
                        await device_hub.broadcast_to_owner(principal.user_id, {"type": "job_update", "job": dispatched_job.model_dump()})
                    else:
                        control_plane.requeue_interrupted_jobs_for_device(
                            principal.user_id, updated.device_id, reason="Desktop offline during decision dispatch."
                        )
        await device_hub.broadcast_to_owner(principal.user_id, {"type": "run_update", "run": updated.model_dump()})
        return {**updated.model_dump(), **auth_response}

    @app.post("/api/cloud/push-tokens")
    def cloud_register_push_token(req: PushTokenRegisterRequest, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "notifications:read")
        rec = control_plane.register_push_token(
            owner_id=principal.user_id,
            expo_push_token=req.expo_push_token,
            platform=req.platform,
            device_id=req.device_id or principal.device_id,
        )
        return rec.model_dump()

    @app.get("/api/cloud/notifications")
    def cloud_list_notifications(request: Request) -> list[dict[str, object]]:
        principal = _require_scope(request, "notifications:read")
        return [n.model_dump() for n in control_plane.list_notifications(principal.user_id)]

    @app.post("/api/cloud/notifications/{notification_id}/read")
    def cloud_read_notification(notification_id: str, request: Request) -> dict[str, object]:
        principal = _require_scope(request, "notifications:read")
        ok = control_plane.mark_notification_read(notification_id, principal.user_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Notification not found")
        return {"ok": True}

    def _ws_guard_ok(websocket: WebSocket) -> tuple[bool, int, str]:
        host_header = (websocket.headers.get("host") or "").split(":", 1)[0].strip().lower()
        if not is_allowed_host(host_header):
            return False, 4403, f"Forbidden Host header: {host_header}"
        if (websocket.headers.get("origin") or "").strip() and not is_same_origin_request(websocket):  # type: ignore[arg-type]
            return False, 4403, "Cross-origin WebSocket connection forbidden"
        client_ip = websocket.client.host if websocket.client else "unknown"
        lim, win = rate_limit_config("auth")
        allowed, _, _ = limiter.check(f"ws:{client_ip}", "auth", lim, win)
        if not allowed:
            return False, 4429, "WebSocket connection rate limit exceeded"
        return True, 0, ""

    @app.websocket("/api/cloud/ws/device")
    async def cloud_ws_device(websocket: WebSocket) -> None:
        ws_ok, ws_code, ws_reason = _ws_guard_ok(websocket)
        if not ws_ok:
            await websocket.close(code=ws_code, reason=ws_reason)
            return
        auth_header = (websocket.headers.get("authorization") or "").strip()
        raw_tok = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        if not raw_tok:
            raw_tok = (websocket.headers.get("x-veripr-token") or "").strip()
        auth = control_plane.authenticate_device_token(raw_tok)
        if auth is None:
            await websocket.close(code=4401, reason="Unauthorized device token")
            return
        dev, owner_id, scopes = auth
        if "worker:execute" not in scopes:
            await websocket.close(code=4403, reason="Missing worker:execute scope")
            return
        await websocket.accept()
        await device_hub.register_device(owner_id, dev.device_id, websocket)
        control_plane.update_device_heartbeat(dev.device_id, owner_id)
        try:
            # Recover any orphaned in-flight jobs and flush queued jobs on reconnect (FIFO)
            recovered = control_plane.requeue_interrupted_jobs_for_device(
                owner_id, dev.device_id, reason="Previous desktop session ended before job completed."
            )
            for rj in recovered:
                await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": rj.model_dump()})
            for queued_job in control_plane.list_queued_jobs_for_device(owner_id, dev.device_id):
                d_job, d_tok = control_plane.mark_job_dispatched(queued_job.job_id, owner_id, dev.device_id)
                if d_job is None:
                    continue
                sent = await device_hub.dispatch_frame(
                    owner_id,
                    dev.device_id,
                    {
                        "type": "job_dispatch",
                        "job_id": d_job.job_id,
                        "job_type": d_job.job_type,
                        "attempt": d_job.attempt_count,
                        "dispatch_token": d_tok,
                        "payload": d_job.payload,
                    },
                )
                if sent:
                    await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": d_job.model_dump()})
                else:
                    control_plane.requeue_interrupted_jobs_for_device(
                        owner_id, dev.device_id, reason="Desktop disconnected during queued-job flush."
                    )
                    break

            while True:
                data = await websocket.receive_json()
                msg_type = str(data.get("type") or "")
                if msg_type in {"hello", "heartbeat"}:
                    caps = DeviceCapabilities.model_validate(data.get("capabilities") or {})
                    repos = data.get("allowed_repos") if isinstance(data.get("allowed_repos"), list) else None
                    control_plane.update_device_heartbeat(dev.device_id, owner_id, capabilities=caps, allowed_repos=repos)
                elif msg_type == "job_progress":
                    job_id = str(data.get("job_id") or "")
                    job, err = control_plane.validate_and_record_device_progress(
                        job_id,
                        owner_id,
                        dev.device_id,
                        job_type=data.get("job_type"),
                        attempt=data.get("attempt"),
                        dispatch_token=str(data.get("dispatch_token") or ""),
                        event_id=str(data.get("event_id") or ""),
                        kind=str(data.get("kind") or "step"),
                        message=str(data.get("message") or ""),
                        data=data.get("data") if isinstance(data.get("data"), dict) else {},
                    )
                    if err or job is None:
                        await websocket.send_json({"type": "job_ack_error", "job_id": job_id, "error": err or "Rejected"})
                    else:
                        await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": job.model_dump()})
                elif msg_type == "job_result":
                    job_id = str(data.get("job_id") or "")
                    ok = bool(data.get("ok", True))
                    msg = str(data.get("message") or "")
                    raw_run = data.get("synced_run")
                    synced_in: SyncedRunPayload | None = None
                    if isinstance(raw_run, dict):
                        try:
                            synced_in = SyncedRunPayload.model_validate(raw_run)
                        except Exception as exc:
                            await websocket.send_json({"type": "job_ack_error", "job_id": job_id, "error": f"Invalid synced_run: {exc}"})
                            continue
                    job, saved_run, err = control_plane.validate_and_complete_device_job(
                        job_id,
                        owner_id,
                        dev.device_id,
                        ok=ok,
                        message=msg,
                        job_type=data.get("job_type"),
                        attempt=data.get("attempt"),
                        dispatch_token=str(data.get("dispatch_token") or ""),
                        synced_run=synced_in,
                    )
                    if err or job is None:
                        await websocket.send_json({"type": "job_ack_error", "job_id": job_id, "error": err or "Rejected"})
                        continue
                    status_val = job.status
                    notif = control_plane.create_notification(
                        owner_id=owner_id,
                        kind=f"job_{status_val}",
                        title=f"{job.job_type} {status_val}",
                        body=msg or f"Completed on {dev.device_name}.",
                        run_id=job.result_run_id,
                        job_id=job_id,
                    )
                    if saved_run is not None:
                        await device_hub.broadcast_to_owner(owner_id, {"type": "run_update", "run": saved_run.model_dump()})
                    await device_hub.broadcast_to_owner(owner_id, {"type": "notification", "notification": notif.model_dump()})
                    await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": job.model_dump()})
                elif msg_type == "job_error":
                    job_id = str(data.get("job_id") or "")
                    err_msg = str(data.get("error") or "Execution error")
                    job, val_err = control_plane.validate_and_fail_device_job(
                        job_id,
                        owner_id,
                        dev.device_id,
                        error=err_msg,
                        job_type=data.get("job_type"),
                        attempt=data.get("attempt"),
                        dispatch_token=str(data.get("dispatch_token") or ""),
                    )
                    if val_err or job is None:
                        await websocket.send_json({"type": "job_ack_error", "job_id": job_id, "error": val_err or "Rejected"})
                        continue
                    notif = control_plane.create_notification(
                        owner_id=owner_id,
                        kind="job_failed",
                        title=f"{job.job_type} failed",
                        body=err_msg,
                        job_id=job_id,
                    )
                    await device_hub.broadcast_to_owner(owner_id, {"type": "notification", "notification": notif.model_dump()})
                    await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": job.model_dump()})
        except WebSocketDisconnect:
            pass
        finally:
            await device_hub.unregister_device(owner_id, dev.device_id, websocket)
            requeued = control_plane.requeue_interrupted_jobs_for_device(
                owner_id, dev.device_id, reason="Desktop disconnected before job completed."
            )
            for rj in requeued:
                await device_hub.broadcast_to_owner(owner_id, {"type": "job_update", "job": rj.model_dump()})

    @app.websocket("/api/cloud/ws/client")
    async def cloud_ws_client(websocket: WebSocket) -> None:
        ws_ok, ws_code, ws_reason = _ws_guard_ok(websocket)
        if not ws_ok:
            await websocket.close(code=ws_code, reason=ws_reason)
            return
        if (websocket.query_params.get("token") or "").strip():
            await websocket.close(code=4401, reason="Query-string tokens are forbidden; use Authorization header.")
            return
        auth_header = (websocket.headers.get("authorization") or "").strip()
        raw_tok = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        if not raw_tok:
            raw_tok = (websocket.headers.get("x-veripr-token") or "").strip()
        principal: AuthPrincipal | None = None
        if raw_tok.startswith("vprd_"):
            principal = _resolve_device_token(raw_tok)
        elif raw_tok:
            principal = verify_token(raw_tok, auth_method="bearer")
        if principal is None:
            await websocket.close(code=4401, reason="Unauthorized")
            return
        readable_scopes = {"jobs:read", "runs:read", "notifications:read", "devices:read"}
        if principal.auth_method == "device" and not (set(principal.scopes) & readable_scopes):
            await websocket.close(code=4403, reason="Device token lacks any client read scope")
            return
        await websocket.accept()
        await device_hub.register_client(
            principal.user_id,
            websocket,
            device_id=principal.device_id,
            auth_method=principal.auth_method,
            scopes=principal.scopes,
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            await device_hub.unregister_client(principal.user_id, websocket)

    @app.get("/api/desktop/dependencies")
    def desktop_dependencies(request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        return detect_local_dependencies(secret_store, cloud_bridge_status=device_bridge.status()).model_dump()

    @app.post("/api/desktop/setup")
    def desktop_setup(req: DesktopSetupRequest, request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        return save_desktop_setup(req, secret_store).model_dump()

    @app.put("/api/desktop/allowed-repos")
    def desktop_allowed_repos(req: AllowedReposUpdateRequest, request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        saved = save_allowed_repos(req.allowed_repos)
        return {"ok": True, "allowed_repos": saved}

    @app.post("/api/desktop/cloud/pair")
    def desktop_cloud_pair(req: DesktopPairRequest, request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        import httpx as _httpx

        cloud_url = req.cloud_url.strip().rstrip("/")
        caps = build_device_capabilities(secret_store)
        allowed = list(load_desktop_config().get("allowed_repos") or [])
        try:
            resp = _httpx.post(
                f"{cloud_url}/api/cloud/pairing/complete",
                json={
                    "pairing_code": req.pairing_code.strip().upper(),
                    "capabilities": caps.model_dump(),
                    "allowed_repos": allowed,
                },
                timeout=10.0,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to reach cloud control plane: {exc}") from exc
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
        data = resp.json()
        dev = data.get("device") or {}
        secret_store.set_secret("CLOUD_URL", cloud_url)
        secret_store.set_secret("CLOUD_DEVICE_ID", str(dev.get("device_id") or ""))
        secret_store.set_secret("CLOUD_OWNER_ID", str(dev.get("owner_id") or ""))
        secret_store.set_secret("CLOUD_DEVICE_TOKEN", str(data.get("device_token") or ""))
        device_bridge.start_if_paired()
        return {"ok": True, "device": dev, "bridge": device_bridge.status()}

    @app.post("/api/desktop/cloud/disconnect")
    def desktop_cloud_disconnect(request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        device_bridge.stop(clear_pairing=True)
        return {"ok": True, "bridge": device_bridge.status()}

    @app.get("/api/desktop/cloud/status")
    def desktop_cloud_status(request: Request) -> dict[str, object]:
        _require_local_desktop(request)
        return device_bridge.status()

    @app.get("/{full_path:path}", response_class=HTMLResponse)
    def spa_fallback(full_path: str, request: Request) -> str:
        if full_path.startswith(("api/", "assets/", "static/")) or full_path in {"api", "assets", "static"}:
            raise HTTPException(status_code=404, detail="Not found")
        return _spa_index(request)

    return app
