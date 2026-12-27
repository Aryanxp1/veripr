from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from veripr import evaluation, observatory_proxy
from veripr.anchor import resolve_comment_in_file
from veripr.cli import main as cli_main
from veripr.diff_parser import load_git_diff
from veripr.memory import VeriPRMemoryStore
from veripr.models import (
    AnchorResult,
    DiffFile,
    DiffLine,
    Finding,
    Hunk,
    ReviewMetrics,
    ReviewRun,
)
from veripr.sandbox import _build_docker_run_cmd, is_sandbox_disabled_on_public_deploy
from veripr.security import SESSION_COOKIE_NAME
from veripr.server import create_app
from veripr.tools import ObservationLedger
from veripr.trajectory import VeriPRTrajectLayer, validate_readonly_sql


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@veripr.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "VeriPR"], cwd=repo, check=True)


def _seed_run(store: VeriPRMemoryStore, run_id: str, owner_id: str, repo_path: str, *, parent_run_id: str | None = None, trace_id: str = "") -> None:
    store.save_run(
        ReviewRun(
            run_id=run_id,
            owner_id=owner_id,
            repo_path=repo_path,
            target_label="workspace",
            created_at="2026-12-26T00:00:00+00:00",
            model="test-model",
            trace_id=trace_id,
            parent_run_id=parent_run_id,
            findings=[
                Finding(
                    id="f-001",
                    path="app.py",
                    title=f"Finding for {owner_id}",
                    content="Details",
                    status="verified",
                    patch_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
                    patch_valid=True,
                )
            ],
            metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
        )
    )


def test_device_token_restricted_to_cloud_routes_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice"}))
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db = tmp_path / "dev_scope.db"
    store = VeriPRMemoryStore(db)
    _seed_run(store, "run_alice", "alice", str(tmp_path / "repo"))
    client = TestClient(create_app(db_path=db))

    pair = client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": "Bearer tok_alice"},
        json={"device_name": "Phone", "platform": "android", "requested_scopes": ["runs:read"]},
    )
    assert pair.status_code == 200
    done = client.post(
        "/api/cloud/pairing/complete",
        json={"pairing_code": pair.json()["pairing_code"], "capabilities": {}, "allowed_repos": []},
    )
    assert done.status_code == 200
    dev_hdr = {"Authorization": f"Bearer {done.json()['device_token']}"}

    assert client.get("/api/cloud/runs", headers=dev_hdr).status_code == 200
    assert client.get("/api/runs", headers=dev_hdr).status_code == 403
    assert client.post("/api/runs/run_alice/findings/f-001/decision", headers=dev_hdr, json={"decision": "approved"}).status_code == 403
    assert client.post("/api/review/preview", headers=dev_hdr, json={"repo_path": str(tmp_path)}).status_code == 403


def test_public_deploy_env_alone_disables_sandbox_and_health_is_minimal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_HOSTNAME", raising=False)
    monkeypatch.delenv("VERIPR_DISABLE_SANDBOX_EXEC", raising=False)
    monkeypatch.delenv("VERIPR_DISALLOW_LOCAL_PATHS", raising=False)
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "adm_tok")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("VERIPR_API_KEY", "dummy-key")

    assert is_sandbox_disabled_on_public_deploy() is True
    db = tmp_path / "pub_sb.db"
    store = VeriPRMemoryStore(db)
    _seed_run(store, "r_pub", "admin", str(tmp_path))
    client = TestClient(create_app(db_path=db))

    unauth_health = client.get("/api/health")
    assert unauth_health.status_code == 200
    assert unauth_health.json()["sandbox_disabled_public"] is True
    assert "has_llm_key" not in unauth_health.json()
    assert "model" not in unauth_health.json()

    resp = client.post("/api/runs/r_pub/findings/f-001/verify-sandbox", headers={"Authorization": "Bearer adm_tok"})
    assert resp.status_code == 403

    cmd = _build_docker_run_cmd(tmp_path, "python:3.12-slim", ["python", "-V"])
    assert "--user" in cmd
    assert cmd[cmd.index("--user") + 1] == "65534:65534"


def test_host_origin_logout_revocation_rate_limit_and_ws_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice_1", "bob": "tok_bob_2"}))
    monkeypatch.setenv("VERIPR_SESSION_SECRET", "audit-secret-key")
    monkeypatch.setenv("VERIPR_RATE_LIMIT_AUTH", "4")
    monkeypatch.delenv("VERIPR_DISABLE_RATE_LIMIT", raising=False)

    assert observatory_proxy.is_allowed_host("") is False
    assert observatory_proxy.is_desktop_ui_origin("https://tauri.localhost:444") is False
    assert observatory_proxy.is_desktop_ui_origin("https://tauri.localhost") is True

    db = tmp_path / "sec_fixes.db"
    store = VeriPRMemoryStore(db)
    _seed_run(store, "run_bob", "bob", str(tmp_path))
    client = TestClient(create_app(db_path=db))

    # Empty host rejected
    assert client.get("/api/health", headers={"Host": ""}).status_code == 403

    # Cross-port loopback Origin CSRF rejected
    assert client.post(
        "/api/auth/login",
        headers={"Host": "127.0.0.1:8787", "Origin": "http://localhost:3000"},
        json={"token": "tok_bob_2"},
    ).status_code == 403
    assert client.post(
        "/api/auth/login",
        headers={"Host": "localhost:8787", "Origin": "http://localhost:9999"},
        json={"token": "tok_bob_2"},
    ).status_code == 403

    # Login, copy cookie, logout -> clear in-memory revocation cache -> fresh app restart -> replay must still fail (401)
    from veripr import security as _sec

    login = client.post("/api/auth/login", json={"token": "tok_bob_2"})
    assert login.status_code == 200
    saved_cookie = login.cookies[SESSION_COOKIE_NAME]
    assert client.post("/api/auth/logout").status_code == 200

    # Simulate full server process restart by clearing in-memory _REVOKED_SESSIONS
    with _sec._SESSION_LOCK:
        _sec._REVOKED_SESSIONS.clear()
    replay_client = TestClient(create_app(db_path=db))
    replay_client.cookies.set(SESSION_COOKIE_NAME, saved_cookie)
    assert replay_client.get("/api/runs").status_code == 401
    assert replay_client.get("/api/auth/me").json()["authenticated"] is False

    # Verify expired SQLite revocation rows are pruned cleanly
    import sqlite3 as _sqlite3
    import time as _time

    rev_store = _sec.SQLiteSessionRevocationStore(db)
    assert rev_store.row_count() >= 1
    conn = _sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT OR REPLACE INTO revoked_sessions (token_hash, expires_at, revoked_at) VALUES (?, ?, ?)",
            ("expired-digest", int(_time.time()) - 10, int(_time.time()) - 20),
        )
        conn.commit()
    finally:
        conn.close()
    assert rev_store.prune_expired() >= 1
    assert rev_store.is_revoked("expired-digest") is False

    # Query-string token and bad Host rejected on WS client endpoint
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/cloud/ws/client?token=tok_alice_1"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/api/cloud/ws/client",
            headers={"Authorization": "Bearer tok_alice_1", "Host": "evil.example"},
        ):
            pass

    # Failed 401 auth requests are rate-limited to 429
    statuses = [
        client.get("/api/runs", headers={"Authorization": "Bearer wrong-tok"}).status_code
        for _ in range(6)
    ]
    assert 429 in statuses


def test_observatory_proxy_enforces_auth_sql_guard_and_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice"}))
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "tok_admin")

    obs = TestClient(observatory_proxy.create_observatory_proxy_app(upstream_url="http://127.0.0.1:59997"))
    assert obs.get("/").status_code == 200
    assert obs.get("/health").status_code == 401
    assert obs.post("/api/v1/query", json={"query": "SELECT 1"}).status_code == 401
    assert obs.post("/mcp", json={}).status_code == 403

    alice = {"Authorization": "Bearer tok_alice"}
    admin = {"Authorization": "Bearer tok_admin"}
    assert obs.get("/api/v1/stats", headers=alice).status_code == 403
    assert obs.post("/api/v1/query", headers=admin, json={"query": "DELETE FROM spans"}).status_code == 400
    assert obs.post("/api/v1/query", headers=admin, json={"query": "DROP TABLE spans"}).status_code == 400
    assert obs.post("/", headers=admin, content="DELETE FROM spans").status_code == 400
    assert obs.post("/api/v1/admin/compact", headers=admin, json={}).status_code == 403
    assert obs.post("/api/v1/spans", headers={**admin, "Origin": "http://testserver"}, json={}).status_code == 403

    # main() must not raise NameError when web bundle preparation fails
    monkeypatch.setattr("veripr.web_bundle.ensure_frontend_bundle", lambda: (_ for _ in ()).throw(RuntimeError("missing bundle")))
    assert observatory_proxy.main([]) == 1


def test_trajectdb_status_and_timeline_multi_tenant_scoping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59992")

    db = tmp_path / "tdb_scope.db"
    store = VeriPRMemoryStore(db)
    _seed_run(store, "run_bob", "bob", str(tmp_path / "b"), trace_id="b" * 32)
    _seed_run(store, "run_alice_child", "alice", str(tmp_path / "a"), parent_run_id="run_bob", trace_id="a" * 32)

    client = TestClient(create_app(db_path=db))
    st = client.get("/api/trajectdb/status", headers={"Authorization": "Bearer tok_alice"})
    assert st.status_code == 200
    assert "binary_path" not in st.json()
    assert "span_count" not in st.json()

    child = store.get_run("run_alice_child", owner_id="alice")
    assert child is not None
    tl = VeriPRTrajectLayer(url="http://127.0.0.1:59992", timeout=0.1).get_timeline(child, store)
    assert "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" not in json.dumps(tl.get("sql_presets", []))


def test_sql_validator_blocks_hash_outfile_and_external_functions() -> None:
    for bad in (
        "SELECT 1 # comment",
        "SELECT * FROM spans INTO OUTFILE '/tmp/x.csv'",
        "SELECT * FROM file('/etc/passwd')",
        "SELECT * FROM url('http://127.0.0.1/secret')",
        "SELECT load_extension('evil')",
    ):
        ok, _ = validate_readonly_sql(bad)
        assert ok is False, f"expected blocked SQL: {bad}"


def test_non_429_turing_error_fails_closed_as_unverified(monkeypatch: pytest.MonkeyPatch) -> None:
    evaluation._reset_turing_rate_limit_cache()
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))

    def _boom(*args, **kwargs):
        if kwargs.get("engine") == "turing":
            raise RuntimeError("connection timeout talking to evaluator")
        class _R:
            score = 0.91
            passed = True
            reason = "local ok"
            error = None
            status = "completed"
        return _R()

    monkeypatch.setattr("fi.evals.evaluate", _boom)
    f = Finding(
        id="f-t",
        path="app.py",
        title="SQLi",
        content="Uses raw f-string in SQL.",
        existing_code="cur.execute(f'SELECT * FROM u WHERE id={uid}')",
        citations=["obs-000001"],
    )
    anc = AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="app.py", start_line=1, end_line=1)
    verdict = evaluation.evaluate_finding(
        f,
        DiffFile(old_path="app.py", new_path="app.py", raw_diff="+cur.execute(f'SELECT * FROM u WHERE id={uid}')"),
        "cur.execute(f'SELECT * FROM u WHERE id={uid}')",
        anc,
        citation_valid=True,
    )
    assert verdict.check_label == "unverified"
    assert verdict.verification_status == "unavailable"
    assert verdict.passed is False
    assert "flagged factual contradiction" not in " ".join(verdict.reasons)


def test_citation_excerpt_grounding_and_ambiguous_in_file_anchor() -> None:
    ledger = ObservationLedger()
    rec = ledger.record("inspect_diff_hunks", "a.py", "Inspected", "File: a.py\n    1 + print(1)")
    ok_unrelated, _, reason = ledger.validate_citations([rec.obs_id], "SQLi", existing_code="cur.execute(f'SELECT {x}')")
    assert ok_unrelated is False
    assert "not grounded" in reason

    ok_match, _, _ = ledger.validate_citations([rec.obs_id], "Debug print", existing_code="print(1)")
    assert ok_match is True

    df = DiffFile(
        old_path="a.py",
        new_path="a.py",
        hunks=[
            Hunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=4,
                header="",
                lines=[
                    DiffLine(kind="added", old_line=None, new_line=1, content="alpha = 1"),
                    DiffLine(kind="added", old_line=None, new_line=2, content="value = user_input"),
                    DiffLine(kind="added", old_line=None, new_line=3, content="beta = 2"),
                    DiffLine(kind="added", old_line=None, new_line=4, content="value = user_input"),
                ],
            )
        ],
    )
    res = resolve_comment_in_file("value = user_input", df)
    assert res.anchored is False
    assert "ambiguous" in res.reason.lower()


def test_local_diff_strips_secrets_and_range_uses_merge_base(tmp_path: Path) -> None:
    repo = tmp_path / "diff_repo"
    _init_git_repo(repo)
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "A"], cwd=repo, check=True, capture_output=True)

    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True, capture_output=True)
    (repo / "pr.txt").write_text("pr change\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=should-never-appear\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "C"], cwd=repo, check=True, capture_output=True)
    head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "checkout", "-"], cwd=repo, check=True, capture_output=True)
    (repo / "mainline.txt").write_text("main move\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "B"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    files, label = load_git_diff(repo, mode="range", base_ref=base_sha, head_ref=head_sha)
    paths = {f.display_path for f in files}
    assert "..." in label
    assert paths == {"pr.txt"}


def test_install_hook_honors_hookspath_worktree_and_binary_backup(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "hk_repo"
    _init_git_repo(repo)
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    custom_hooks = repo / "custom-hooks"
    custom_hooks.mkdir()
    subprocess.run(["git", "config", "core.hooksPath", "custom-hooks"], cwd=repo, check=True)
    raw_bytes = b"\x7fELF\x00\xff\xfe\r\nBINARYHOOK"
    (custom_hooks / "pre-commit").write_bytes(raw_bytes)

    assert cli_main(["install-hook", "--repo", str(repo), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert Path(out["hook_path"]).resolve() == (custom_hooks / "pre-commit").resolve()
    installed = (custom_hooks / "pre-commit").read_text(encoding="utf-8")
    assert '  "$HOOK_DIR/pre-commit.veripr.bak" "$@"' in installed
    assert 'sh "$HOOK_DIR/pre-commit.veripr.bak"' not in installed
    assert (custom_hooks / "pre-commit.veripr.bak").read_bytes() == raw_bytes

    assert cli_main(["install-hook", "--repo", str(repo), "--uninstall", "--json"]) == 0
    capsys.readouterr()
    assert (custom_hooks / "pre-commit").read_bytes() == raw_bytes

    # Linked worktree support (.git is a file)
    wt = tmp_path / "wt_linked"
    subprocess.run(["git", "worktree", "add", str(wt), "-b", "wt-branch"], cwd=repo, check=True, capture_output=True)
    assert (wt / ".git").is_file()
    assert cli_main(["install-hook", "--repo", str(wt), "--json"]) == 0
    wt_out = json.loads(capsys.readouterr().out)
    assert wt_out["ok"] is True
