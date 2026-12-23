from __future__ import annotations

import argparse
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from veripr import cli
from veripr.memory import VeriPRMemoryStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_memory_store_falls_back_when_default_home_db_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    blocked_home = tmp_path / "blocked_home"
    fallback_cwd = tmp_path / "cwd"
    fallback_temp = tmp_path / "temp"
    blocked_home.mkdir()
    fallback_cwd.mkdir()
    fallback_temp.mkdir()

    monkeypatch.delenv("VERIPR_DB_PATH", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: blocked_home))
    monkeypatch.setattr(Path, "cwd", staticmethod(lambda: fallback_cwd))
    monkeypatch.setattr("veripr.memory.tempfile.gettempdir", lambda: str(fallback_temp))

    orig_init = VeriPRMemoryStore._init_schema

    def fake_init(self: VeriPRMemoryStore) -> None:
        if self.db_path == blocked_home / ".veripr" / "veripr.db":
            raise sqlite3.OperationalError("unable to open database file")
        orig_init(self)

    monkeypatch.setattr(VeriPRMemoryStore, "_init_schema", fake_init)

    store = VeriPRMemoryStore()
    assert store.db_path == fallback_cwd / ".veripr" / "veripr.db"
    assert store.db_path.exists()
    err = capsys.readouterr().err
    assert "VeriPR DB fallback active" in err


def test_memory_store_explicit_db_path_stays_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = tmp_path / "explicit.db"

    def fail_init(self: VeriPRMemoryStore) -> None:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(VeriPRMemoryStore, "_init_schema", fail_init)

    with pytest.raises(sqlite3.OperationalError):
        VeriPRMemoryStore(db_path=explicit)


def test_cmd_serve_returns_zero_when_already_healthy(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    opened: list[str] = []
    monkeypatch.setattr(cli, "_probe_veripr_health", lambda host, port, timeout=0.6: True)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url) or True)

    args = argparse.Namespace(host="127.0.0.1", port=8787, db=None, open=True, no_open=False)
    rc = cli._cmd_serve(args)
    assert rc == 0
    assert opened == ["http://127.0.0.1:8787/studio"]
    assert "already running" in capsys.readouterr().out


def test_start_py_launches_without_pythonpath(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    port = _free_port()
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["VERIPR_DB_PATH"] = str(tmp_path / "launcher.db")

    proc = subprocess.Popen(
        [sys.executable, str(repo_root / "start.py"), "--no-open", "--no-install", "--port", str(port)],
        cwd=str(repo_root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        health_ok = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                pytest.fail(f"start.py exited early ({proc.returncode}): stdout={out!r} stderr={err!r}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.5) as resp:
                    if resp.status == 200:
                        health_ok = True
                        break
            except Exception:
                time.sleep(0.25)
        assert health_ok, "start.py did not serve /api/health within 20s"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/studio", timeout=2.0) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8", errors="replace")
            assert 'id="root"' in html
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
