from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ASSETS_DIR = _WEB_DIR / "assets"
_STATIC_DIR = _WEB_DIR / "static"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def allowed_hosts() -> set[str]:
    raw = os.getenv("VERIPR_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver")
    allowed = {h.strip().lower() for h in raw.split(",") if h.strip()}
    render_host = (os.getenv("RENDER_EXTERNAL_HOSTNAME") or "").strip().lower()
    if render_host:
        allowed.add(render_host)
    return allowed


def is_allowed_host(host_header: str) -> bool:
    if not host_header:
        return False
    allowed = allowed_hosts()
    if "*" in allowed or host_header in allowed:
        return True
    if (os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_HOSTNAME")) and host_header.endswith(".onrender.com"):
        return True
    return False


def is_desktop_ui_origin(origin: str) -> bool:
    raw = (origin or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.username or parsed.password or parsed.params or parsed.query or parsed.fragment:
        return False
    if parsed.path not in {"", "/"}:
        return False
    scheme = (parsed.scheme or "").strip().lower()
    host = (parsed.hostname or "").strip().lower()
    try:
        port = parsed.port
    except ValueError:
        return False
    if scheme == "http" and host in {"localhost", "127.0.0.1"} and port == 3030:
        return True
    if scheme == "tauri" and host == "localhost" and port is None:
        return True
    if scheme in {"http", "https"} and host == "tauri.localhost" and port in {None, 80, 443}:
        return True
    return False


def _effective_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def is_same_origin_request(request: Request) -> bool:
    """Block cross-site browser Origin headers before proxying or handling state-changing endpoints."""
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return True
    if origin.lower() == "null":
        return False
    parsed = urlparse(origin)
    origin_scheme = (parsed.scheme or "").strip().lower()
    origin_host = (parsed.hostname or "").strip().lower()
    try:
        origin_port = _effective_port(origin_scheme, parsed.port)
    except ValueError:
        return False
    if not origin_host:
        return False
    if os.getenv("VERIPR_DESKTOP_MODE") == "1" and is_desktop_ui_origin(origin):
        return True
    host_raw = (request.headers.get("host") or "").strip()
    if not host_raw:
        return False
    host_parsed = urlparse(f"http://{host_raw}")
    host_name = (host_parsed.hostname or "").strip().lower()
    try:
        host_port = host_parsed.port
    except ValueError:
        return False
    if not host_name:
        return False
    if host_name == "testserver":
        return origin_host in allowed_hosts() or origin_host in _LOOPBACK_HOSTS
    if host_port is None:
        req_scheme = (request.url.scheme or "http").strip().lower()
        host_port = _effective_port(req_scheme, None)
    return origin_host == host_name and origin_port == host_port

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
    "origin",
    "referer",
}


async def forward_trajectdb_request(
    request: Request,
    upstream_base: str,
    target_path: str,
    *,
    timeout: float = 30.0,
) -> Response:
    """Forward raw TrajectDB HTTP / OTLP / ClickHouse / MCP traffic cleanly."""
    upstream_url = f"{upstream_base.rstrip('/')}{target_path}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    fwd_headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in _HOP_BY_HOP_HEADERS
    }
    fwd_headers["accept-encoding"] = "identity"
    body = await request.body()
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            resp = await client.request(
                request.method,
                upstream_url,
                headers=fwd_headers,
                content=body if body else None,
            )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"TrajectDB backend ({upstream_base}) unreachable: {exc}",
            ) from exc

    resp_headers = {
        k: v
        for k, v in resp.headers.items()
        if k.lower() not in {"content-length", "content-encoding", "transfer-encoding", "connection"}
    }
    return Response(content=resp.content, status_code=resp.status_code, headers=resp_headers)


def studio_origin_for(request: Request) -> str:
    configured = (os.getenv("VERIPR_STUDIO_ORIGIN") or "").strip().rstrip("/")
    if configured:
        return configured
    host = (request.headers.get("host") or "127.0.0.1").split(":", 1)[0] or "127.0.0.1"
    port_env = (os.getenv("VERIPR_STUDIO_PORT") or "").strip()
    ports = [int(port_env)] if port_env.isdigit() else list(range(8787, 8808))
    for port in ports:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.15) as resp:
                if resp.status == 200:
                    return f"http://{host}:{port}"
        except Exception:
            continue
    return f"http://{host}:8787"


def _observatory_html(request: Request) -> str:
    html = (_WEB_DIR / "index.html").read_text(encoding="utf-8")
    snippet = f"<script>window.__VERIPR_STUDIO_ORIGIN__={json.dumps(studio_origin_for(request))};</script>"
    return html.replace("</head>", snippet + "\n</head>", 1)


_PROXY_GET_EXACT = {"health", "api/v1/stats", "api/v1/autocomplete", "api/v1/branches"}
_PROXY_GET_TRACE_RE = re.compile(r"^api/v1/traces/[A-Za-z0-9._-]+/(tree|timeline|cache)$")
_PROXY_POST_READ_EXACT = {
    "api/v1/search",
    "api/v1/search/hybrid",
    "api/v1/clusters",
    "api/v1/failures/cluster",
    "api/v1/branches/diff",
    "api/v1/experiments/diff",
}
_PROXY_POST_REPLAY_RE = re.compile(r"^api/v1/replay/[A-Za-z0-9._-]+/[0-9]+$")
_PROXY_POST_INGEST_EXACT = {"v1/traces", "api/v1/spans", "api/v1/scores", "api/v1/branches"}
_PROXY_POST_BRANCH_SPANS_RE = re.compile(r"^api/v1/branches/[A-Za-z0-9._%-]+/spans$")


def _authorize_observatory_request(request: Request) -> JSONResponse | None:
    from .security import auth_is_required, resolve_request_principal

    if not auth_is_required():
        return None
    principal, auth_msg = resolve_request_principal(request)
    if principal is None:
        return JSONResponse({"detail": auth_msg or "Authentication required."}, status_code=401)
    if principal.auth_method == "device" or not principal.is_admin:
        return JSONResponse(
            {"detail": "Forbidden: Observatory proxy requires admin privileges."},
            status_code=403,
        )
    return None


def _validate_ch_query(sql_text: str) -> JSONResponse | None:
    from .trajectory import validate_readonly_sql

    ok_sql, sql_msg = validate_readonly_sql(sql_text)
    if not ok_sql:
        return JSONResponse({"detail": sql_msg}, status_code=400)
    return None


def create_observatory_proxy_app(upstream_url: str = "http://127.0.0.1:4319") -> FastAPI:
    app = FastAPI(title="TrajectDB Observatory (VeriPR)", docs_url=None, redoc_url=None)
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="assets")
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.middleware("http")
    async def host_origin_and_security_headers(request: Request, call_next):
        host_header = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
        if not is_allowed_host(host_header):
            return JSONResponse({"detail": f"Forbidden Host header: {host_header}"}, status_code=403)
        if not is_same_origin_request(request):
            return JSONResponse({"detail": "Cross-origin requests to Observatory proxy are forbidden."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    @app.get("/favicon.svg")
    def favicon() -> FileResponse:
        path = _WEB_DIR / "favicon.svg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Favicon not found")
        return FileResponse(path, media_type="image/svg+xml")

    @app.get("/provider-icons-NOTICE.txt")
    def notice() -> FileResponse:
        path = _WEB_DIR / "provider-icons-NOTICE.txt"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Notice not found")
        return FileResponse(path, media_type="text/plain")

    @app.api_route("/", methods=["GET", "POST", "HEAD", "OPTIONS"])
    async def root_or_clickhouse(request: Request) -> Response:
        # ClickHouse HTTP passes ?query=... on GET or POST bodies; browser Observatory UI hits plain GET /
        has_ch_query = "query" in request.query_params or "default_format" in request.query_params
        if request.method == "GET" and not has_ch_query:
            html_file = _WEB_DIR / "index.html"
            if html_file.is_file():
                return HTMLResponse(_observatory_html(request))
        denied = _authorize_observatory_request(request)
        if denied is not None:
            return denied
        query_sql = str(request.query_params.get("query") or "")
        if not query_sql and request.method.upper() == "POST":
            raw_body = await request.body()
            query_sql = raw_body.decode("utf-8", errors="replace").strip()
        if query_sql:
            bad = _validate_ch_query(query_sql)
            if bad is not None:
                return bad
        return await forward_trajectdb_request(request, upstream_url, "/")

    @app.get("/ui", response_class=HTMLResponse)
    @app.get("/observatory", response_class=HTMLResponse)
    def observatory_page(request: Request) -> Response:
        html_file = _WEB_DIR / "index.html"
        if not html_file.is_file():
            return JSONResponse(
                {"detail": "Observatory web bundle is not built yet. Run `cd frontend && npm run build`."},
                status_code=503,
            )
        return HTMLResponse(_observatory_html(request))

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def proxy_all(full_path: str, request: Request) -> Response:
        clean = full_path.strip("/")
        if ".." in clean.split("/") or clean == "mcp" or clean.startswith("mcp/"):
            return JSONResponse({"detail": f"Endpoint /{clean} is not exposed by Observatory proxy."}, status_code=403)
        denied = _authorize_observatory_request(request)
        if denied is not None:
            return denied

        method = request.method.upper()
        if method == "GET":
            if clean not in _PROXY_GET_EXACT and not _PROXY_GET_TRACE_RE.match(clean):
                return JSONResponse(
                    {"detail": f"Endpoint GET /{clean} is not exposed by Observatory proxy."},
                    status_code=403,
                )
        elif method == "POST":
            if clean == "api/v1/query":
                raw_body = await request.body()
                try:
                    payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                except Exception:
                    return JSONResponse({"detail": "Invalid JSON payload for /api/v1/query."}, status_code=400)
                sql_text = str(payload.get("query") or payload.get("sql") or "")
                bad = _validate_ch_query(sql_text)
                if bad is not None:
                    return bad
            elif clean == "api/v1/admin/compact":
                if os.getenv("VERIPR_ALLOW_ADMIN_PROXY") != "1":
                    return JSONResponse(
                        {"detail": "Compaction requires VERIPR_ALLOW_ADMIN_PROXY=1."},
                        status_code=403,
                    )
            elif clean.startswith("api/v1/admin/"):
                return JSONResponse(
                    {"detail": f"Admin endpoint POST /{clean} is forbidden."},
                    status_code=403,
                )
            elif clean in _PROXY_POST_READ_EXACT or _PROXY_POST_REPLAY_RE.match(clean):
                pass
            elif clean in _PROXY_POST_INGEST_EXACT or _PROXY_POST_BRANCH_SPANS_RE.match(clean):
                # Allow SDK/OTLP ingest only from non-browser clients (no Origin header)
                if (request.headers.get("origin") or "").strip():
                    return JSONResponse(
                        {"detail": "Browser-originated writes to Observatory ingest endpoints are forbidden."},
                        status_code=403,
                    )
            else:
                return JSONResponse(
                    {"detail": f"Endpoint POST /{clean} is not exposed by Observatory proxy."},
                    status_code=403,
                )
        else:
            return JSONResponse(
                {"detail": f"HTTP {method} is not allowed on Observatory proxy."},
                status_code=403,
            )

        return await forward_trajectdb_request(request, upstream_url, f"/{clean}")

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VeriPR-styled TrajectDB Observatory Gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4318)
    parser.add_argument("--upstream", default=os.getenv("TRAJECTDB_ENGINE_URL") or "http://127.0.0.1:4319")
    args = parser.parse_args(argv)
    from .web_bundle import ensure_frontend_bundle

    try:
        ensure_frontend_bundle()
    except Exception as exc:
        print(f"Could not prepare the Observatory web bundle: {exc}", file=sys.stderr)
        return 1
    uvicorn.run(create_observatory_proxy_app(args.upstream), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
