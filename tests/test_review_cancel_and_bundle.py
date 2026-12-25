from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from veripr.agent import ReviewCancelled, VeriPRAgent
from veripr.memory import VeriPRMemoryStore
from veripr.models import ReviewMetrics, ReviewRun
from veripr.server import create_app
from veripr.web_bundle import bundle_is_stale


def _git_repo_with_change(repo: Path) -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
    target = repo / "app.py"
    target.write_text("def keep():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    target.write_text("def keep():\n    return False\n", encoding="utf-8")


def test_cancelled_review_is_not_saved(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _git_repo_with_change(repo)
    store = VeriPRMemoryStore(tmp_path / "cancel.db")
    agent = VeriPRAgent(backend=object(), model="scripted-test", memory=store)  # type: ignore[arg-type]

    with pytest.raises(ReviewCancelled):
        agent.review_repository(repo, mode="workspace", should_stop=lambda: True)

    assert store.list_runs() == []


def test_review_stream_stops_when_client_disconnects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    _git_repo_with_change(repo)
    stopped = {"value": False}
    finished = {"value": False}

    class _SlowAgent:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def review_repository(self, repo_path: str, **kwargs: object) -> ReviewRun:
            should_stop = kwargs.get("should_stop")
            deadline = time.time() + 4
            while time.time() < deadline:
                if callable(should_stop) and should_stop():
                    stopped["value"] = True
                    raise ReviewCancelled("Review cancelled")
                time.sleep(0.05)
            finished["value"] = True
            return ReviewRun(
                run_id="run_should_not_finish",
                owner_id="local",
                repo_path=str(repo_path),
                target_label="workspace",
                created_at="2026-12-25T00:00:00+00:00",
                model="stub",
                metrics=ReviewMetrics(),
            )

    monkeypatch.setattr("veripr.server.VeriPRAgent", _SlowAgent)
    client = TestClient(create_app(db_path=tmp_path / "stream.db"))
    with client.stream(
        "POST",
        "/api/review/stream",
        json={"repo_path": str(repo), "mode": "workspace"},
    ) as resp:
        assert resp.status_code == 200

    deadline = time.time() + 2
    while time.time() < deadline and not stopped["value"]:
        time.sleep(0.05)
    assert stopped["value"] is True
    assert finished["value"] is False


def test_branch_stream_stops_when_client_disconnects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store_path = tmp_path / "branch-stream.db"
    parent = ReviewRun(
        run_id="run_parent_branch",
        owner_id="local",
        repo_path=str(tmp_path / "repo"),
        target_label="workspace",
        created_at="2026-12-25T00:00:00+00:00",
        model="stub",
        metrics=ReviewMetrics(),
    )
    VeriPRMemoryStore(store_path).save_run(parent)
    stopped = {"value": False}
    finished = {"value": False}

    class _SlowAgent:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def branch_review(self, parent_run: ReviewRun, **kwargs: object) -> ReviewRun:
            should_stop = kwargs.get("should_stop")
            deadline = time.time() + 4
            while time.time() < deadline:
                if callable(should_stop) and should_stop():
                    stopped["value"] = True
                    raise ReviewCancelled("Review cancelled")
                time.sleep(0.05)
            finished["value"] = True
            return parent_run

    monkeypatch.setattr("veripr.server.VeriPRAgent", _SlowAgent)
    client = TestClient(create_app(db_path=store_path))
    with client.stream(
        "POST",
        "/api/trajectories/run_parent_branch/branch/stream",
        json={"from_step": 0},
    ) as resp:
        assert resp.status_code == 200

    deadline = time.time() + 2
    while time.time() < deadline and not stopped["value"]:
        time.sleep(0.05)
    assert stopped["value"] is True
    assert finished["value"] is False


def test_bundle_is_stale_when_frontend_source_is_newer(tmp_path: Path) -> None:
    frontend = tmp_path / "frontend"
    web = tmp_path / "web"
    (frontend / "src").mkdir(parents=True)
    web.mkdir()
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    source = frontend / "src" / "App.tsx"
    source.write_text("export default function App() { return null }\n", encoding="utf-8")
    index = web / "index.html"
    index.write_text("<html></html>", encoding="utf-8")

    older = time.time() - 30
    newer = time.time()
    os.utime(index, (older, older))
    os.utime(source, (newer, newer))
    assert bundle_is_stale(frontend, web) is True

    os.utime(source, (older, older))
    os.utime(index, (newer, newer))
    assert bundle_is_stale(frontend, web) is False
