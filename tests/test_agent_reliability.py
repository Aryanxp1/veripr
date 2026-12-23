from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from veripr.agent import (
    OpenAIChatBackend,
    VeriPRAgent,
    _normalize_category,
    _normalize_severity,
    _sanitize_messages_for_gemini,
)
from veripr.memory import VeriPRMemoryStore


@dataclass
class _Fn:
    name: str
    arguments: str


@dataclass
class _TC:
    id: str
    function: _Fn
    extra_content: dict[str, Any] | None = None


@dataclass
class _Msg:
    content: str | None
    tool_calls: list[_TC] | None = None


@dataclass
class _Choice:
    message: _Msg


@dataclass
class _Usage:
    total_tokens: int = 12


@dataclass
class _Resp:
    choices: list[_Choice]
    usage: _Usage = field(default_factory=_Usage)


def test_normalize_category_and_severity_synonyms() -> None:
    assert _normalize_category("robustness") == "bug"
    assert _normalize_category("Reliability") == "bug"
    assert _normalize_category("correctness") == "bug"
    assert _normalize_category("perf") == "performance"
    assert _normalize_category("sec") == "security"
    assert _normalize_category("completely_novel_label") == "other"

    assert _normalize_severity("moderate") == "medium"
    assert _normalize_severity("WARNING") == "medium"
    assert _normalize_severity("severe") == "high"
    assert _normalize_severity("blocker") == "critical"
    assert _normalize_severity("nit") == "low"
    assert _normalize_severity("unknown_sev") == "medium"


def test_submit_finding_normalizes_enums_and_deduplicates(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def parse(v):\n    return int(v)\n", encoding="utf-8")

    class _Backend:
        def __init__(self) -> None:
            self.turn = 0

        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature: float = 0.1):
            if "conservative diff-proof fact-checker" in messages[0]["content"]:
                return _Resp([_Choice(_Msg('{"drop": []}'))])
            self.turn += 1
            if self.turn == 1:
                return _Resp([_Choice(_Msg(None, [_TC("t1", _Fn("read_repo_file", json.dumps({"path": "app.py"})))]))])
            if self.turn == 2:
                payload = json.dumps(
                    {
                        "path": "app.py",
                        "title": "Unhandled ValueError on non-numeric input",
                        "content": "`parse` raises ValueError for invalid input [[obs-000001]].",
                        "category": "robustness",
                        "severity": "moderate",
                        "existing_code": "    return int(v)",
                        "citations": ["obs-000001"],
                    }
                )
                return _Resp(
                    [
                        _Choice(
                            _Msg(
                                None,
                                [
                                    _TC("t2", _Fn("submit_finding", payload)),
                                    _TC("t3", _Fn("submit_finding", payload)),
                                ],
                            )
                        )
                    ]
                )
            return _Resp([_Choice(_Msg(None, [_TC("t4", _Fn("task_done", json.dumps({"summary_markdown": "Done [[obs-000001]]."})))]))])

    store = VeriPRMemoryStore(tmp_path / "rel.db")
    agent = VeriPRAgent(backend=_Backend(), model="test-model", memory=store)
    run = agent.review_repository(repo, mode="scan")

    assert len(run.findings) == 1
    assert run.findings[0].category == "bug"
    assert run.findings[0].severity == "medium"


def test_gemini_thought_signature_sanitization_and_non_gemini_untouched() -> None:
    messages = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "a", "arguments": "{}"},
                    "extra_content": {"google": {"thought_signature": "real_sig_123"}},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "b", "arguments": "{}"},
                },
            ],
        },
    ]

    sanitized = _sanitize_messages_for_gemini(messages)
    assert sanitized[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "real_sig_123"
    assert sanitized[1]["tool_calls"][1]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"
    # Original input list/dicts must remain unmodified
    assert "extra_content" not in messages[1]["tool_calls"][1]

    captured: list[tuple[str, list[dict[str, Any]]]] = []

    class _FakeCompletions:
        def __init__(self, tag: str) -> None:
            self._tag = tag

        def create(self, **kwargs):
            captured.append((self._tag, kwargs["messages"]))
            return _Resp([_Choice(_Msg("ok"))])

    class _FakeChat:
        def __init__(self, tag: str) -> None:
            self.completions = _FakeCompletions(tag)

    class _FakeClient:
        def __init__(self, tag: str) -> None:
            self.chat = _FakeChat(tag)

    backend = OpenAIChatBackend(api_key="k", base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
    backend._client = _FakeClient("gemini")  # type: ignore[assignment]
    backend._fallback_client = None
    backend.create_completion(model="gemini-3.5-flash-lite", messages=messages)
    assert captured[-1][1][1]["tool_calls"][1]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"

    openai_backend = OpenAIChatBackend(api_key="k", base_url="https://api.openai.com/v1")
    openai_backend._client = _FakeClient("openai")  # type: ignore[assignment]
    openai_backend._fallback_client = None
    openai_backend.create_completion(model="gpt-4o-mini", messages=messages)
    assert "extra_content" not in captured[-1][1][1]["tool_calls"][1]
