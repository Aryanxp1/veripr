from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from veripr.agent import VeriPRAgent
from veripr.memory import VeriPRMemoryStore


@dataclass
class _Fn:
    name: str
    arguments: str


@dataclass
class _ToolCall:
    id: str
    function: _Fn


@dataclass
class _Message:
    content: str | None
    tool_calls: list[_ToolCall] | None = None


@dataclass
class _Choice:
    message: _Message


@dataclass
class _Usage:
    total_tokens: int = 120


@dataclass
class _Resp:
    choices: list[_Choice]
    usage: _Usage = field(default_factory=_Usage)


class _ScriptedBackend:
    """Deterministic multi-round tool-calling LLM double testing every anti-hallucination gate."""

    def __init__(self) -> None:
        self.round = 0

    def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, temperature: float = 0.1) -> Any:
        sys_prompt = messages[0]["content"]
        if "code location assistant" in sys_prompt:
            return _Resp([_Choice(_Message(content=""))])
        if "conservative diff-proof fact-checker" in sys_prompt:
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content=json.dumps(
                                {
                                    "drop": [
                                        {
                                            "id": "f-004",
                                            "reason": "Diff explicitly checks `if not user_id:` on line 2.",
                                        }
                                    ]
                                }
                            )
                        )
                    )
                ]
            )

        self.round += 1
        if self.round == 1:
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content="Inspecting diff hunks first.",
                            tool_calls=[
                                _ToolCall("tc_1", _Fn("inspect_diff_hunks", json.dumps({"path": "api/users.py"}))),
                                _ToolCall("tc_2", _Fn("read_repo_file", json.dumps({"path": "api/users.py", "start_line": 1, "end_line": 20}))),
                            ],
                        )
                    )
                ]
            )
        if self.round == 2:
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content="Submitting findings.",
                            tool_calls=[
                                # f-001: Valid grounded SQL injection with real observation IDs
                                _ToolCall(
                                    "tc_3",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "api/users.py",
                                                "title": "SQL injection in delete_user",
                                                "content": "Using f-string SQL inside `db.execute` allows SQL injection via `user_id`.",
                                                "category": "security",
                                                "severity": "critical",
                                                "existing_code": "    db.execute(f\"DELETE FROM users WHERE id = '{user_id}'\")",
                                                "suggestion_code": "    db.execute(\"DELETE FROM users WHERE id = ?\", (user_id,))",
                                                "citations": ["obs-000001", "obs-000002"],
                                            }
                                        ),
                                    ),
                                ),
                                # f-002: Hallucinated snippet not in diff/file -> quarantined_ungrounded
                                _ToolCall(
                                    "tc_4",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "api/users.py",
                                                "title": "Unclosed Redis pool",
                                                "content": "connect_redis leaks connections.",
                                                "category": "bug",
                                                "severity": "high",
                                                "existing_code": "client = connect_redis(ssl=False)",
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                # f-003: Real snippet + real citation, but fabricated backticked symbol `verify_jwt_token` -> quarantined_eval
                                _ToolCall(
                                    "tc_5",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "api/users.py",
                                                "title": "JWT bypass via verify_jwt_token",
                                                "content": "Calling `verify_jwt_token` skips expiry validation.",
                                                "category": "security",
                                                "severity": "high",
                                                "existing_code": "    db.commit()",
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                # f-004: Anchored + cited, but contradicted by diff -> quarantined_fact_check
                                _ToolCall(
                                    "tc_6",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "api/users.py",
                                                "title": "Missing empty user_id guard",
                                                "content": "delete_user does not guard against empty `user_id`.",
                                                "category": "bug",
                                                "severity": "medium",
                                                "existing_code": "    if not user_id:",
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _ToolCall(
                                    "tc_7",
                                    _Fn(
                                        "task_done",
                                        json.dumps(
                                            {
                                                "summary_markdown": "Reviewed `api/users.py` [[obs-000001]] [[obs-000002]]."
                                            }
                                        ),
                                    ),
                                ),
                            ],
                        )
                    )
                ]
            )
        return _Resp([_Choice(_Message(content="Done"))])


def test_agent_catches_all_hallucination_classes_and_records_traces(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    # Prevent fi.evals lazy dotenv loading from enabling remote Turing mid-test; isolate deterministic + Stage 4 gates.
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))
    repo = tmp_path / "repo"
    (repo / "api").mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    target = repo / "api" / "users.py"
    target.write_text("def keep():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(repo), check=True, capture_output=True)

    target.write_text(
        "def delete_user(db, user_id: str):\n"
        "    if not user_id:\n"
        "        raise ValueError('empty')\n"
        "    db.execute(f\"DELETE FROM users WHERE id = '{user_id}'\")\n"
        "    db.commit()\n",
        encoding="utf-8",
    )

    store = VeriPRMemoryStore(tmp_path / "veripr.db")
    agent = VeriPRAgent(backend=_ScriptedBackend(), model="scripted-test", memory=store)
    run = agent.review_repository(repo, mode="workspace")

    by_id = {f.id: f for f in run.findings}
    assert by_id["f-001"].status == "verified"
    assert by_id["f-001"].anchor.start_line == 4
    assert by_id["f-001"].patch_valid is True

    assert by_id["f-002"].status == "quarantined_ungrounded"
    assert by_id["f-003"].status == "quarantined_eval"
    assert by_id["f-004"].status == "quarantined_fact_check"

    assert run.metrics.verified_count == 1
    assert run.metrics.quarantined_ungrounded == 1
    assert run.metrics.quarantined_eval == 1
    assert run.metrics.quarantined_fact_check == 1
    assert run.summary_citations_valid is True
    assert len(run.spans) >= 4
    assert any(s.name == "veripr.review" for s in run.spans)


def test_benchmark_runner_and_cloud_fallback(monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "0")
    from veripr.benchmark import run_benchmark

    report = run_benchmark()
    assert report["cases_count"] == 12
    assert report["total_candidate_findings"] == 24
    assert report["veripr_true_positives_kept"] == 12
    assert report["veripr_false_positives_leaked"] == 0
    assert report["veripr_hallucinations_caught"] == 12
    assert len(report["ablation"]) == 3

    # Ensure non-429 Turing cloud failures fail closed (never silently fall back to local pass)
    import pytest

    from veripr import evaluation

    class _FakeResult:
        def __init__(self, status="completed", score=0.9, reason="ok", error=None):
            self.status = status
            self.score = score
            self.passed = score >= 0.5
            self.reason = reason
            self.error = error

    calls = []

    def _fake_timeout(eval_name=None, **kwargs):
        calls.append((eval_name, kwargs.get("engine")))
        if kwargs.get("engine") == "turing":
            return _FakeResult(status="failed", score=0.0, error="timeout")
        return _FakeResult(status="completed", score=0.85, reason="local ok")

    evaluation._reset_turing_rate_limit_cache()
    monkeypatch.setattr("fi.evals.evaluate", _fake_timeout)
    with pytest.raises(RuntimeError, match="Turing evaluator error: timeout"):
        evaluation._run_fi_metric(
            "groundedness",
            engine="turing",
            model="turing_flash",
            augment=False,
            input="q",
            output="o",
            context="c",
        )
    assert calls == [("groundedness", "turing")]

    # Ensure HTTP 429 rate-limit responses still fall back transparently to local heuristics
    rl_calls = []

    def _fake_rl(eval_name=None, **kwargs):
        rl_calls.append((eval_name, kwargs.get("engine")))
        if kwargs.get("engine") == "turing":
            return _FakeResult(status="failed", score=0.0, error="429 rate_limit exceeded")
        return _FakeResult(status="completed", score=0.85, reason="local ok")

    evaluation._reset_turing_rate_limit_cache()
    monkeypatch.setattr("fi.evals.evaluate", _fake_rl)
    score, passed, reason, used_engine = evaluation._run_fi_metric(
        "groundedness",
        engine="turing",
        model="turing_flash",
        augment=False,
        input="q",
        output="o",
        context="c",
    )
    assert used_engine == "local"
    assert passed is True
    assert "fallback(local)" in reason
    assert rl_calls == [("groundedness", "turing"), ("groundedness", "local")]
    evaluation._reset_turing_rate_limit_cache()


def test_gemini_extra_content_preserved_and_sse_events(tmp_path: Path) -> None:
    repo = tmp_path / "gem_repo"
    repo.mkdir()
    (repo / "app.py").write_text("def danger(x):\n    return eval(x)\n", encoding="utf-8")

    class _FakeToolCall:
        def __init__(self, id_: str, name: str, arguments: str, extra: dict[str, Any] | None = None):
            self.id = id_
            self.function = _Fn(name, arguments)
            self.extra_content = extra

    seen_extras: list[Any] = []

    class _GeminiLikeBackend:
        def __init__(self) -> None:
            self.turn = 0

        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature: float = 0.1):
            if "conservative diff-proof fact-checker" in messages[0]["content"]:
                return _Resp([_Choice(_Message(content='{"drop": []}'))])
            self.turn += 1
            if self.turn == 1:
                return _Resp([_Choice(_Message(content=None, tool_calls=[
                    _FakeToolCall("g1", "read_repo_file", json.dumps({"path": "app.py", "start_line": 1, "end_line": 5}), {"google": {"thought_signature": "sig_abc"}})
                ]))])
            for m in messages:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    seen_extras.append(m["tool_calls"][0].get("extra_content"))
            return _Resp([_Choice(_Message(content=None, tool_calls=[
                _FakeToolCall("g2", "task_done", json.dumps({"summary_markdown": "Checked [[obs-000001]]."}))
            ]))])

    events: list[dict[str, Any]] = []
    agent = VeriPRAgent(backend=_GeminiLikeBackend(), model="gemini-test", memory=VeriPRMemoryStore(tmp_path / "g.db"))
    run = agent.review_repository(repo, mode="scan", on_event=events.append)
    assert seen_extras == [{"google": {"thought_signature": "sig_abc"}}]
    assert run.summary_citations_valid is True
    assert any(e.get("stage") == "tool" and e.get("name") == "read_repo_file" for e in events)
