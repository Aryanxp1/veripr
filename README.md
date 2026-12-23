<div align="center">

<img src="docs/assets/veripr-logo.svg" alt="VeriPR Logo" width="380" />

### Grounded Enterprise PR Review & Safe-Patch Agent

*Deterministic Quote Anchoring · Immutable `[[obs-xxxxxx]]` Evidence · Future AGI `traceAI` & `turing` Evals · TrajectDB OTLP/ATQL & Counterfactual Branching · Isolated Git Worktree Sandbox*

[![VeriPR CI](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI + React](https://img.shields.io/badge/Stack-FastAPI%20%2B%20React%2018-009688?logo=fastapi&logoColor=white)](veripr/server.py)
[![Future AGI](https://img.shields.io/badge/Future%20AGI-TraceAI%20%2B%20Turing%20Evals-2BDE5E)](veripr/telemetry.py)
[![TrajectDB](https://img.shields.io/badge/TrajectDB-OTLP%20%2B%20ATQL%20%2B%20CoW-EC4899)](veripr/trajectory.py)
[![Render Ready](https://img.shields.io/badge/Deploy-Render%20Blueprint-46E3B7?logo=render&logoColor=black)](render.yaml)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

<br />

**Supported Model Providers (OpenAI-Compatible + Automatic Cross-Provider Failover)**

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

**Track:** Track 02 — Engineering at Enterprise Scale (`Future AGI Hacks`) + TrajectDB Side Quest · **Author:** [Aryan Vishwakarma](https://github.com/Aryanxp1)

</div>

---

## Problem Solved

Engineering teams lose hours triaging noisy AI pull-request reviews because standard assistants emit generic lint comments, ignore repository rules, hallucinate line numbers or nonexistent APIs, or propose unvalidated patches.

**VeriPR** inspects real local diffs, full repositories, and GitHub PR URLs against your team's rulebook ([`.veripr/rules.json`](.veripr/rules.json)), anchors every claim to verbatim code and immutable tool observations, gates outputs through **Future AGI Evals (`turing` + local fallback)**, verifies candidate patches inside an isolated **`git worktree` sandbox**, streams full execution trajectories into **TrajectDB**, and requires **explicit human sign-off** before applying patches or commenting on GitHub.

---

## Architecture

<p align="center">
  <img src="docs/assets/veripr-architecture.svg" alt="VeriPR Grounded Verification and TrajectDB Architecture" width="100%" />
</p>

### 4-Layer Anti-Hallucination & Trajectory Pipeline

1. **Observation Ledger (`[[obs-xxxxxx]]`):** Every `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, and `inspect_python_symbols` call mints an immutable observation ID. Findings or summary claims lacking valid observations are blocked (`quarantined_citation`).
2. **Deterministic Quote Anchoring:** Models never guess line numbers. VeriPR matches quoted `existing_code` verbatim across added diff lines, full files, deleted old-side hunks, and unique cross-file locations before hard-quarantining unlocatable/ambiguous claims (`quarantined_ungrounded`).
3. **Future AGI Evals (`turing`) + Deterministic Guards:** Combines `groundedness` and `is_factually_consistent` on Future AGI Turing (with automatic rate-limit fallback to local heuristics) alongside backticked-symbol checking and keyword-omission contradiction detection (`quarantined_eval`).
4. **Diff-Proof Fact-Checker & Worktree Sandbox:** Conservative diff-proof filtering (`quarantined_fact_check`), followed by detached `git worktree` patch compilation/testing (`py_compile`, `pytest`, `tsc`) and explicit human approval before `git apply` or GitHub PR posting.
5. **TrajectDB Trajectory Layer & Counterfactual Branching:** Streams OTLP spans (`/v1/traces`), lifecycle stages, and HITL scores into TrajectDB alongside SQLite without replacing local persistence—enabling live SQL/ATQL queries (`SHOW TREE`, `ANALYZE CACHE`, `DIFF TRAJECTORIES`) and genuine live counterfactual re-execution (`branch_review`) from any checkpoint step under alternate models or rule sets.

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

1. **Architecture Study with REA (`Reverse Engineer Anything`):** Analyzed proven diff-anchoring mechanics (old-side vs new-side hunk anchoring), cross-file quote relocation, ordered rule maps (`.veripr/rules.json`), conservative diff-proof filtering, and dark minimalist review viewer workflows—then engineered VeriPR from scratch in Python, FastAPI, and React 18 around verifiable hallucination quarantine.
2. **Agent Core & Provider Failover ([`veripr/agent.py`](veripr/agent.py), [`veripr/tools.py`](veripr/tools.py)):** Built a provider-agnostic OpenAI-compatible tool-calling loop preserving Gemini 3.x `extra_content.google.thought_signature` across tool turns, automatic cross-provider failover (`VERIPR_FALLBACK_*`), and path-traversal sandboxing.
3. **Future AGI TraceAI & Turing Evals ([`veripr/telemetry.py`](veripr/telemetry.py), [`veripr/evaluation.py`](veripr/evaluation.py)):** Integrated `fi-instrumentation-otel` + `traceai-openai` + `ai-evaluation` (`turing` + thread-safe local fallback).
4. **TrajectDB Layer & Observatory ([`veripr/trajectory.py`](veripr/trajectory.py), [`veripr/observatory_proxy.py`](veripr/observatory_proxy.py)):** Added non-blocking OTLP export, structured span/score ingestion, genuine step-level counterfactual re-execution, and an inverted crimson-magenta Observatory UI matching VeriPR's design system at `:4318` and `/observatory`.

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
│   └── web/                  # Pre-built React portal assets served by both :8787 and :4318
├── frontend/                 # Vite + React 18 + TypeScript + Tailwind SPA + NeuralMatrixCanvas
├── scripts/                  # Render build & startup automation scripts
├── benchmarks/               # 8-scenario / 16-candidate hallucination benchmark dataset
├── tests/                    # Automated test suite (26 tests: anchoring, ledger, agent, HITL, security, SARIF, Gate Probe, sandbox pytest, TrajectDB)
├── .github/workflows/ci.yml  # Automated GitHub Actions CI (pytest + 8/8 benchmark gate + React build)
├── docs/examples/            # Drop-in GitHub Actions PR review + SARIF 2.1.0 Code Scanning workflow
├── docs/assets/              # Vector brand logo & architecture diagram SVGs
├── docs/screenshots/         # Captured UI, Studio & Observatory verification screenshots
├── render.yaml               # One-click Render Blueprint deployment manifest
├── CONTEXT.md                # Full engineering & IDE handoff context
├── LICENSE                   # MIT License
└── pyproject.toml
```

---

## Setup & Usage (Reproducible Steps)

### 1. Local Install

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

> **TrajectDB Engine Binary (Optional for SQL/ATQL & Observatory):** Download the official binary for your platform from [`future-agi/trajectdb` releases](https://github.com/future-agi/trajectdb/releases) into `~/.veripr/bin/` (e.g. `trajectdb.exe` on Windows) or add `trajectdb` to `PATH`. VeriPR degrades cleanly to SQLite when TrajectDB is offline.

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

# Scaffold custom .veripr/ team rules in any repository (additive & idempotent)
veripr init --repo .

# Review local workspace/staged/range diffs, any GitHub repository URL, or GitHub PR
veripr review --repo . --mode auto
veripr review --repo https://github.com/Aryanxp1/catizen
veripr review --pr owner/repo#123
veripr scan --repo . --max-files 10 --sarif veripr.sarif --fail-on high

# Inspect, export HTML or SARIF 2.1.0, verify patches in isolated git worktree, approve/apply, query trajectories
veripr sessions list
veripr sessions export <run_id> --format sarif --out veripr.sarif
veripr verify-patch <run_id> <finding_id>
veripr decide <run_id> <finding_id> --decision approved
veripr apply-patch <run_id> <finding_id>
veripr trajectdb query "SELECT model, conversation_id AS branch, COUNT(*) AS spans FROM spans GROUP BY model, branch"
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md

# Launch VeriPR Portal & Live Studio (http://127.0.0.1:8787)
# Routes: / (Portal), /studio (Live Studio + Rules/Memory), /observatory (TrajectDB Observatory), /benchmark (Ablation + Live 4-Layer Red-Team Lab), /docs, /blog, /api/docs
veripr serve
```

### 4. Deploy to Render (One-Click Blueprint)

[`render.yaml`](render.yaml), [`scripts/render_build.sh`](scripts/render_build.sh), and [`scripts/render_start.sh`](scripts/render_start.sh) bundle VeriPR, the React portal, and the Linux TrajectDB engine behind Render's single public `$PORT`:

1. In Render Dashboard → **New +** → **Blueprint** → select `Aryanxp1/veripr`.
2. Fill in secret env vars (`VERIPR_API_KEY`, `FI_API_KEY`, `FI_SECRET_KEY`, and optionally `VERIPR_FALLBACK_API_KEY` / `GITHUB_TOKEN`).
3. Deploy — Studio serves at `/studio` and the inverted crimson-magenta TrajectDB Observatory serves at `/observatory`.

### 5. Run Tests & Eval Benchmark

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

1. **`turing` HTTP 429 Fallback & Omission Contradiction Detector:** Detected that `ai-evaluation` could return `score=None` on cloud rate-limit windows without raising; fixed automatic fallback to `local` scoring plus deterministic missing-argument contradiction detection (`timeout=10` vs `"without any timeout"`), preserving `8/8` (`100%`) accuracy during cloud quota limits.
2. **Thread-Safety & Rule Reference Grounding:** Serialized local `fi.evals` heuristics behind `_LOCAL_EVAL_LOCK` to prevent concurrent NLI corruption and exempted matched rule doc names (`security_api.md`) from false missing-symbol drops.
3. **Gemini `thought_signature` & `scan` Prioritization:** Preserved `extra_content.google.thought_signature` across tool-calling rounds and prioritized source code over config YAML during repository scans.
4. **Hardened Security & Cloud Boundaries:** Enforced single-target patch containment (`validate_patch_targets`), `.env`/key secret blocking across scanner & agent tools, git flag-injection guards, strict read-only SQL/ATQL + `/api/v1/*` Observatory allowlists, same-origin CSRF checks, and automatic Render local-filesystem isolation with optional `VERIPR_ACCESS_TOKEN` auth.

---

## Documentation & License

- Full developer & IDE handoff guide: [`CONTEXT.md`](CONTEXT.md)
- Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
