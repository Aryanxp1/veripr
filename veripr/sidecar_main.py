from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time

import uvicorn

from veripr.secret_store import EncryptedSecretStore
from veripr.server import create_app

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _pick_free_port(host: str) -> int:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "observatory":
        from veripr.observatory_proxy import main as observatory_main

        return observatory_main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "mcp":
        from veripr.mcp_server import run_stdio_server

        return run_stdio_server()

    parser = argparse.ArgumentParser(description="VeriPR Desktop Sidecar (loopback-only FastAPI backend)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(raw_argv)

    host = str(args.host).strip()
    if host not in _LOOPBACK_HOSTS:
        print(
            f"REFUSED: desktop sidecar must bind strictly to loopback (got {host!r}).",
            file=sys.stderr,
            flush=True,
        )
        return 2

    os.environ["VERIPR_DESKTOP_MODE"] = "1"
    os.environ.setdefault("VERIPR_PUBLIC_DEPLOY", "0")
    EncryptedSecretStore().load_into_env(overwrite=False)

    port = int(args.port) if int(args.port) > 0 else _pick_free_port(host)
    app = create_app()

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    start_failed = threading.Event()

    def _announce_ready() -> None:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if server.started:
                break
            time.sleep(0.05)
        if not server.started:
            print("VeriPR sidecar failed to start before the ready timeout.", file=sys.stderr, flush=True)
            start_failed.set()
            server.should_exit = True
            return
        app.state.device_bridge.start_if_paired()
        print(
            f"VERIPR_SIDECAR_READY {json.dumps({'host': host, 'port': port})}",
            flush=True,
        )

    threading.Thread(target=_announce_ready, name="veripr-sidecar-ready", daemon=True).start()
    try:
        server.run()
    finally:
        try:
            app.state.device_bridge.stop(clear_pairing=False)
        except Exception:
            pass
    if start_failed.is_set() or not server.started:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
