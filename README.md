<div align="center">

<img src="docs/assets/veripr-logo.svg" alt="VeriPR Logo" width="380" />

### Grounded Enterprise PR Review & Safe-Patch Agent

*Deterministic Quote Anchoring · Immutable `[[obs-xxxxxx]]` Evidence · Future AGI `traceAI` & `turing` Evals · TrajectDB OTLP/ATQL & Counterfactual Branching · Isolated Git Worktree Sandbox*

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20React%2018-009688?logo=fastapi&logoColor=white)](veripr/server.py)
[![Future AGI](https://img.shields.io/badge/Future%20AGI-TraceAI%20%2B%20Turing%20Evals-2BDE5E)](veripr/telemetry.py)
[![TrajectDB](https://img.shields.io/badge/TrajectDB-OTLP%20%2B%20ATQL%20%2B%20CoW-EC4899)](veripr/trajectory.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

<br />

**Supported Model Providers (OpenAI-Compatible + Auto Failover)**

<img src="frontend/src/assets/providers/gemini.svg" alt="Gemini" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/openai.svg" alt="OpenAI" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/anthropic.svg" alt="Anthropic" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/deepseek.svg" alt="DeepSeek" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/mistral.svg" alt="Mistral" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/qwen.svg" alt="Qwen" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/xai.svg" alt="xAI" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/kimi.svg" alt="Kimi" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/minimax.svg" alt="MiniMax" width="22" /> &nbsp;
<img src="frontend/src/assets/providers/zai.svg" alt="Z.ai" width="22" />

<br />

**Track:** Track 02 — Engineering at Enterprise Scale (`Future AGI Hacks`) · **Author:** [Aryan Vishwakarma](https://github.com/Aryanxp1)

</div>

---

## Problem Solved

Engineering teams lose hours triaging noisy AI pull-request reviews because standard assistants emit generic lint comments, ignore repository rules, hallucinate line numbers or nonexistent APIs, or propose unvalidated patches.

**VeriPR** inspects real local diffs, full repositories, and GitHub PR URLs against your team's rulebook ([`.veripr/rules.json`](.veripr/rules.json)), anchors every claim to verbatim code and immutable tool observations, gates outputs through **Future AGI Evals (`turing` + local fallback)**, verifies candidate patches inside an isolated **`git worktree` sandbox**, streams full execution trajectories into **TrajectDB**, and requires **explicit human sign-off** before applying patches or commenting on GitHub.

---

## Architecture

```mermaid
flowchart TD
    In["Git Diff / Local Repo / GitHub Repo or PR URL"] --> Rules["1. TeamRuleEngine (.veripr/rules.json + security sniffer)"]
    Rules --> Loop["2. Tool-Calling Agent Loop + Checkpoints + SQLite Repo Memory"]
    Loop --> Ledger["ObservationLedger [[obs-000001]]..N"]
    Loop --> Anchor["3. Deterministic Quote Anchor + Cross-File Relocation"]
    Anchor --> Gate["4. Future AGI Turing ai-evaluation + Symbol & Omission Traps"]
    Gate --> FC["5. Conservative Diff-Proof Fact-Checker"]
    FC -->|Passed| Verified["Verified Finding + Unified Git Patch"]
    FC -->|Failed| Quarantined["Hard Quarantine (ungrounded / citation / eval / fact_check / memory)"]
    Verified --> Sandbox["6. Isolated git worktree Sandbox (py_compile / pytest / tsc)"]
    Sandbox --> HITL["7. Human-in-the-Loop Gate (Approve / Reject -> Memory / GitHub PR)"]
    Loop --> Telemetry["Future AGI TraceAI + OpenTelemetry OTLP (/v1/traces)"]
    Telemetry --> TrajectDB["TrajectDB (:4318 Observatory / :4319 Engine) - ATQL, Scores, CoW Branches & Replay"]
```

### Verification Pipeline (Zero Hallucinations Shipped)

1. **Observation Ledger (`[[obs-xxxxxx]]`):** Every `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, and `inspect_python_symbols` call mints an immutable observation ID. Findings or summary claims lacking valid observations are blocked (`quarantined_citation`).
2. **Deterministic Quote Anchoring:** LLMs never guess line numbers. VeriPR matches quoted `existing_code` verbatim across added diff lines, full files, deleted old-side hunks, and unique cross-file locations before hard-quarantining unlocatable/ambiguous claims (`quarantined_ungrounded`).
3. **Future AGI Evals (`turing`) + Deterministic Guards:** Combines `groundedness` and `is_factually_consistent` on Future AGI Turing (with rate-limit local fallback) with backticked-symbol checking and missing-parameter omission detection (`quarantined_eval`).
4. **Diff-Proof Fact-Checker:** Conservative pass filtering claims contradicted directly by the diff (`quarantined_fact_check`).
5. **TrajectDB Trajectory Layer & Counterfactual Branching:** Streams OpenTelemetry spans + full lifecycle stages + HITL scores into TrajectDB without replacing SQLite, allowing interactive SQL/ATQL history exploration and genuine live counterfactual re-execution (`branch_review`) from any checkpoint step under alternate models or rule sets.

---

## Live Portal, Studio & TrajectDB Observatory Showcase

### 1. VeriPR Portal Hero (`http://127.0.0.1:8787/`)
![VeriPR Portal Home](docs/screenshots/portal-hero.png)

### 2. Grounded Review, Turing Evals & Worktree Sandbox Verification
![VeriPR Live Studio Findings and Sandbox Verification](docs/screenshots/studio-live-review.png)

### 3. TrajectDB Trajectory Explorer, Live SQL/ATQL & Counterfactual Branching
![VeriPR Trajectory Explorer and Counterfactual Branching](docs/screenshots/studio-trajectory-explorer.png)

### 4. TrajectDB Observatory — Inverted Crimson-Magenta Edition (`http://127.0.0.1:4318/` & `/observatory`)
![TrajectDB Observatory UI](docs/screenshots/trajectdb-observatory-4318.png)

### 5. Evidence Ledger & Future AGI TraceAI Span Waterfall
![VeriPR Evidence Ledger and Trace Waterfall](docs/screenshots/studio-trace-waterfall.png)

### 6. 8-Scenario / 16-Candidate Anti-Hallucination Ablation Benchmark
![VeriPR Benchmark Ablation](docs/screenshots/benchmark-live.png)

---

## How VeriPR Was Built

1. **Architecture Study with REA (`Reverse Engineer Anything`):** Analyzed proven diff-anchoring patterns (`AnchorResult` / old-side vs new-side hunk anchoring), cross-file quote relocation, ordered rule maps (`.veripr/rules.json`), conservative diff-proof filtering, and minimalist code-review UI workflows—then engineered VeriPR natively in Python, FastAPI, and React 18 around verifiable hallucination blocking.
2. **Agent Core & Resilience ([`veripr/agent.py`](veripr/agent.py), [`veripr/tools.py`](veripr/tools.py)):** Built a provider-agnostic OpenAI-compatible tool-calling loop supporting Google Gemini (preserving `thought_signature` `extra_content` across tool turns), OpenRouter failover (`VERIPR_FALLBACK_*`), and strict path-traversal sandboxing.
3. **Future AGI Tracing & Turing Evals ([`veripr/telemetry.py`](veripr/telemetry.py), [`veripr/evaluation.py`](veripr/evaluation.py)):** Wired `fi-instrumentation-otel` + `traceai-openai` alongside `ai-evaluation` (`turing` + local fallback with quota cooldown protection).
4. **TrajectDB Trajectory Layer & Observatory ([`veripr/trajectory.py`](veripr/trajectory.py), [`veripr/observatory_proxy.py`](veripr/observatory_proxy.py)):** Layered TrajectDB alongside SQLite over OTLP `/v1/traces`, ATQL (`SHOW TREE`, `SHOW TIMELINE`, `DIFF TRAJECTORIES`), CoW branches, genuine step-level counterfactual re-execution, and an inverted crimson-magenta Observatory UI matching VeriPR's design system on port `4318` and `/observatory`.

### Project Structure

```text
veripr/
├── veripr/
│   ├── agent.py              # Grounded tool-calling agent, Gemini thought_signature & branch_review
│   ├── anchor.py             # Deterministic quote anchoring, cross-file relocation & git patch checks
│   ├── diff_parser.py        # Unified diff parser & source-prioritized repo scanner
│   ├── evaluation.py         # Future AGI Turing + local fallback + symbol & omission traps
│   ├── github_bridge.py      # Safe local/PR resolution, gh CLI integration & human patch application
│   ├── memory.py             # SQLite session store & dismissed false-positive feedback memory
│   ├── models.py             # Pydantic models (ReviewRun, Finding, ObservationRecord, Checkpoints)
│   ├── observatory_proxy.py  # Transparent TrajectDB gateway serving inverted VeriPR UI on :4318
│   ├── reporting.py          # Cross-session compare & self-contained HTML export
│   ├── rules.py              # Glob rule matcher + security content-sniffer (.veripr/rules.json)
│   ├── sandbox.py            # Detached git worktree sandbox verification
│   ├── server.py             # FastAPI REST/SSE portal + /api/trajectdb + /api/v1 passthrough
│   ├── telemetry.py          # Future AGI traceAI + OpenTelemetry OTLP exporter to TrajectDB
│   ├── trajectory.py         # TrajectDB OTLP/SQL/ATQL/CoW branching & counterfactual demo
│   ├── cli.py                # Full CLI (doctor, config, review, scan, sessions, trajectdb, serve)
│   └── web/                  # Built React portal assets served by both :8787 and :4318
├── frontend/                 # Vite + React 18 + TypeScript + Tailwind SPA + NeuralMatrixCanvas
├── benchmarks/               # 8-scenario / 16-candidate hallucination benchmark dataset
├── tests/                    # Automated test suite (anchoring, ledger, agent, HITL, TrajectDB)
├── .veripr/                  # Team rule manifest & domain markdown policies
├── docs/screenshots/         # Captured UI & Studio verification screenshots
├── LICENSE                   # MIT License
└── pyproject.toml
```

---

## Setup & Usage (Reproducible Steps)

### 1. Install

```bash
git clone https://github.com/Aryanxp1/veripr.git
cd veripr

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev,trajectdb]"
```

> **TrajectDB Engine Binary (Optional for SQL/ATQL & Observatory):** Download the official binary for your platform from [`future-agi/trajectdb` releases](https://github.com/future-agi/trajectdb/releases) into `~/.veripr/bin/` (e.g. `trajectdb.exe` on Windows) or add `trajectdb` to `PATH`. VeriPR automatically degrades cleanly to SQLite when TrajectDB is offline.

### 2. Configure `.env`

```bash
cp .env.example .env
```

Or configure cleanly via CLI (`.env` is git-ignored):

```bash
veripr config providers
veripr config set --preset gemini VERIPR_API_KEY=your_gemini_key FI_API_KEY=your_fi_key FI_SECRET_KEY=your_fi_secret
# Optional automatic failover provider:
veripr config set VERIPR_FALLBACK_BASE_URL=https://openrouter.ai/api/v1 VERIPR_FALLBACK_MODEL=nvidia/nemotron-3.5-lightning:free VERIPR_FALLBACK_API_KEY=your_openrouter_key
```

### 3. Run Live (CLI + Web Studio + Observatory)

```bash
# Verify LLM connectivity + Future AGI TraceAI & Turing Evals + TrajectDB
veripr doctor --probe

# Start TrajectDB engine (:4319) + VeriPR Observatory Gateway (:4318 HTTP/OTLP/UI)
veripr trajectdb start
veripr trajectdb sync
veripr trajectdb demo        # Live counterfactual: default rules vs security_api.md

# Review local workspace/staged/range diffs, any GitHub repository URL, or GitHub PR
veripr review --repo . --mode auto
veripr review --repo https://github.com/Aryanxp1/catizen
veripr review --pr owner/repo#123
veripr scan --repo . --max-files 10

# Inspect, verify patches in isolated git worktree, approve/apply, query trajectories
veripr sessions list
veripr verify-patch <run_id> <finding_id>
veripr decide <run_id> <finding_id> --decision approved
veripr apply-patch <run_id> <finding_id>
veripr trajectdb query "SELECT model, conversation_id AS branch, COUNT(*) AS spans FROM spans GROUP BY model, branch"
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md

# Launch VeriPR Portal & Live Studio (http://127.0.0.1:8787)
# Routes: / (Portal), /studio (Live Studio), /observatory (TrajectDB Observatory), /benchmark, /docs, /blog, /api/docs
veripr serve
```

### 4. Run Tests & Eval Benchmark

```bash
veripr eval
pytest tests -v
```

---

## Future AGI Tracing & Evals (Measured Results & Fixes)

Running `veripr eval` over [benchmarks/pr_eval_dataset.json](benchmarks/pr_eval_dataset.json) (**8 realistic PR/diff scenarios, 16 candidates: 8 true positives + 8 hallucination traps**):

| System Configuration | Precision | Recall | F1 Score | True Positives Kept | Hallucinations Leaked |
|---|---:|---:|---:|---:|---:|
| **VeriPR Full 4-Layer Gate (`turing` + deterministic)** | **100.00%** | **100.00%** | **100.00%** | **8 / 8** | **0 / 8 (0% leaked)** |
| Anchoring + Ledger Only (no AI eval / symbol trap) | 72.73% | 100.00% | 84.21% | 8 / 8 | 3 / 8 leaked |
| Naive Diff Prompting Baseline | 50.00% | 100.00% | 66.67% | 8 / 8 | 8 / 8 leaked |

### Reliability Improvements Verified via Traces & Evals

1. **`turing` HTTP 429 Fallback & Omission Contradiction Detector:** Detected that `ai-evaluation` could return `score=None` on cloud rate-limit windows without raising; fixed fallback to `local` scoring plus deterministic missing-argument contradiction detection (`timeout=10` vs `"without any timeout"`), maintaining `8/8` (`100%`) benchmark accuracy even during cloud quota limits.
2. **Thread-Safety & Rule Reference Grounding:** Serialized `local` `fi.evals` heuristics behind `_LOCAL_EVAL_LOCK` to stop concurrent NLI corruption and exempted matched rule doc names (`security_api.md`) from false missing-symbol drops.
3. **Gemini `thought_signature` & `scan` Prioritization:** Preserved `extra_content.google.thought_signature` across tool-calling rounds and ranked source files above config YAML during full-repo scans.
4. **Cross-Origin Loopback Proxy Hygiene:** Stripped conflicting `Origin` and `zstd` negotiation mismatches in [veripr/observatory_proxy.py](veripr/observatory_proxy.py) while forwarding OTLP, ClickHouse HTTP SQL, REST, and MCP traffic transparently to TrajectDB.

---

## License

Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
