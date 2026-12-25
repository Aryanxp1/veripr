from __future__ import annotations

import argparse
import json
import os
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
        return True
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
    if scheme in {"http", "https"} and host == "tauri.localhost":
        return True
    return False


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
    if not origin_host:
        return False
    if os.getenv("VERIPR_DESKTOP_MODE") == "1" and is_desktop_ui_origin(origin):
        return True
    host_header = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
    if host_header == "testserver":
        return origin_host in allowed_hosts() or origin_host in _LOOPBACK_HOSTS
    if host_header in _LOOPBACK_HOSTS:
        return origin_host in _LOOPBACK_HOSTS
    return origin_host == host_header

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
        return await forward_trajectdb_request(request, upstream_url, f"/{full_path}")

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
