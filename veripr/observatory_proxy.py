from __future__ import annotations

import argparse
import os
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ASSETS_DIR = _WEB_DIR / "assets"
_STATIC_DIR = _WEB_DIR / "static"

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


def create_observatory_proxy_app(upstream_url: str = "http://127.0.0.1:4319") -> FastAPI:
    app = FastAPI(title="TrajectDB Observatory (VeriPR)", docs_url=None, redoc_url=None)
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="assets")
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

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
                return HTMLResponse(html_file.read_text(encoding="utf-8"))
        return await forward_trajectdb_request(request, upstream_url, "/")

    @app.get("/ui", response_class=HTMLResponse)
    @app.get("/observatory", response_class=HTMLResponse)
    def observatory_page() -> str:
        return (_WEB_DIR / "index.html").read_text(encoding="utf-8")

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
    uvicorn.run(create_observatory_proxy_app(args.upstream), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
