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
├── benchmarks/               # 24-candidate Gate Suite (pr_eval_dataset.json), 6-PR E2E Suite (e2e_pr_cases.json) & saved E2E report
├── tests/                    # Automated test suite (30 tests, 0 skipped in CI with live TrajectDB binary)
├── .github/workflows/ci.yml  # Automated GitHub Actions CI (live trajectdb binary + 30 pytest tests + 24-candidate gate + React build)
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

### 5. Run Tests, Gate Suite & End-to-End Live PR Benchmark

```bash
# 24-candidate 4-layer Verification Gate Ablation Suite (fails if Turing didn't run when --require-turing is set)
veripr eval --require-turing

# Real 6-PR End-to-End Live Agent Benchmark (4 buggy PRs + 2 clean control PRs in temp git repos)
veripr eval --e2e --save-report --require-turing

# Full automated test suite (set VERIPR_REQUIRE_LIVE_TRAJECTDB=1 to require real trajectdb binary tests with zero skips)
pytest tests -v -rs
```

---

## Benchmarks & Future AGI TraceAI / Turing Evidence

VeriPR deliberately separates **Gate Verification** (testing whether Layers 1–4 block hallucinations on pre-labelled candidates) from **End-to-End Live PR Review** (testing whether the full LLM agent discovers planted bugs on real git PRs without raising false alarms on clean PRs).

### A. Live End-to-End 6-PR Benchmark ([`benchmarks/e2e_pr_cases.json`](benchmarks/e2e_pr_cases.json) · [`benchmarks/last_e2e_report.json`](benchmarks/last_e2e_report.json))

Measured live (`veripr eval --e2e --save-report`, `gemini-3.5-flash-lite` + Future AGI `turing_flash`, `2026-12-23T06:53Z`, `43,178` tokens):

| Metric | Measured Result | Evidence / Notes |
|---|---:|---|
| **End-to-End Precision** | **100.00%** | `6` true positives, **`0` false positives** across all 6 git PRs |
| **Clean Control PR False Positives** | **0 / 2** | Zero spurious comments emitted on `e2e-05` (parameterized SQL) & `e2e-06` (canonical path helper) |
| **Strict 1-to-1 Atomic Recall** | **75.00%** (`6 / 8`) | Agent found all 8 bugs, but merged 2 pairs into combined findings (`e2e-01`, `e2e-03`); strict 1-to-1 scorer penalizes merged reports honestly |
| **End-to-End F1** | **85.71%** | Real uninflated score — never hardcoded as 100% |
| **Future AGI Turing Eval Coverage** | **6 / 6 (100%)** | `0` local fallbacks, `0` unavailable evals; live Trace IDs recorded in [`benchmarks/last_e2e_report.json`](benchmarks/last_e2e_report.json) |

### B. 24-Candidate Verification Gate Ablation Suite ([`benchmarks/pr_eval_dataset.json`](benchmarks/pr_eval_dataset.json))

Measures the 4-layer verification gate alone across **12 multi-language PR scenarios (Python, TypeScript, Go — 24 pre-labelled candidates: 12 true bugs + 12 hallucination/contradiction traps)**:

| Gate Configuration | Precision | Recall | F1 Score | True Positives Kept | Traps Leaked |
|---|---:|---:|---:|---:|---:|
| **VeriPR Full 4-Layer Gate (`turing` + deterministic)** | **100.00%** | **100.00%** | **100.00%** | **12 / 12** | **0 / 12 (0% leaked)** |
| Anchoring + Ledger Only (no AI eval / symbol trap) | 63.16% | 100.00% | 77.42% | 12 / 12 | 7 / 12 leaked |
| Naive Diff Prompting Baseline (no verification gate) | 50.00% | 100.00% | 66.67% | 12 / 12 | 12 / 12 leaked |

### Fail-Closed Verification States

VeriPR never silently approves unverified checks. Both `EvalVerdict` and `SandboxVerificationResult` emit explicit states:

- **`verified`**: Full check ran and passed (Future AGI Turing eval passed, or worktree `git apply` + syntax + `pytest`/`tsc` passed).
- **`partially_verified`**: Reduced check passed with explicit disclosure (`local` heuristic fallback without Turing, or worktree `git apply` + syntax with `checks_skipped` listing missing/skipped unit tests).
- **`unavailable`**: Required check could not run (evaluator exception, non-git target directory, or missing worktree) — **eval errors fail closed (`passed=False`)** and **non-git patches are never marked `patch_valid=True`**.
- **`failed`**: Check executed and failed — **`apply_approved_patch` refuses any patch whose sandbox run failed**.

### Real Bugs Caught & Fixed via Future AGI Traces & Evals

1. **Language Keyword Symbol Trap & Fail-Closed Evaluator:** Expanding the gate suite to 24 candidates revealed real comments recommending a `` `with` `` block were falsely quarantined as missing code symbols (`case-09`), and an uncaught `ai-evaluation` exception could fail open. Added `keyword.kwlist` + JS/Go keywords to `_LANG_BUILTINS` and strict fail-closed `unavailable` handling in [`veripr/evaluation.py`](veripr/evaluation.py).
2. **`turing` HTTP 429 Fallback & Omission Contradiction Detector:** Detected `ai-evaluation` returning `score=None` on cloud rate-limit windows; added transparent `partially_verified` local fallback (`fallback_reason` preserved) plus deterministic missing-argument contradiction detection (`timeout=10`, `limit=capped`, `algorithms=[...]`).
3. **Rule Reference Grounding & Thread-Safe Local Eval:** Serialized local `fi.evals` behind `_LOCAL_EVAL_LOCK` and exempted matched rule filenames (`security_api.md`) from false missing-symbol drops.
4. **Hardened Security & Cloud Boundaries:** Enforced single-target patch containment (`validate_patch_targets`), `.env`/key secret blocking across scanner & agent tools, git flag-injection guards, strict read-only SQL/ATQL + `/api/v1/*` Observatory allowlists, same-origin CSRF checks, and automatic Render local-filesystem isolation with optional `VERIPR_ACCESS_TOKEN`.

---

## 5-Minute Technical Judge Demo

Every claim above can be verified live in under 5 minutes:

1. **0:00–0:45 · Verify Live Stack (`veripr doctor --probe`):** Confirm live LLM connectivity, Future AGI `traceAI` + `turing_flash` evaluation, and TrajectDB binary health (`veripr trajectdb start`).
2. **0:45–1:45 · Live Review, Team Rules & Worktree Sandbox (`/studio`):** Open **Rules & Memory** to inspect `.veripr/rules.json` + content sniffer triggers, then click **1-Click Vulnerable PR Demo**. Open a verified finding → click **Line Diff** → **Approve** → **Verify in Sandbox** (watch detached `git worktree` run `py_compile` AND `pytest -q tests/test_orders.py`!) → download **Export SARIF 2.1** (verified findings only).
3. **1:45–2:55 · TrajectDB OTLP, Live SQL & Real Counterfactual Branching (`/studio` Trajectory tab + `/observatory`):** Inspect the step-by-step timeline, compare the `default.md` baseline vs `security_api.md` counterfactual branch (catching extra auth-bypass & path-traversal issues), and execute `SHOW TREE` / `DIFF TRAJECTORIES` / SQL directly in the crimson-magenta Observatory (`/observatory` or `:4318`).
4. **2:55–4:00 · Live Red-Team Lab & Honest E2E Benchmark (`/benchmark`):** Try to sneak 4 hallucination traps (including `timeout=10` contradicted omission and fabricated `[[obs-999999]]`) past `POST /api/gate/probe`, inspect the **Live 6-PR E2E Benchmark** (`100%` precision, `0/2` clean-PR FPs, `75%` atomic recall, real Trace IDs), and run `veripr eval --require-turing`.
5. **4:00–5:00 · CI/CD & Fail-Closed Scrutiny:** Inspect green GitHub Actions CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) running all 30 tests against the real SHA256-verified `trajectdb` binary (`0` skipped), plus the drop-in SARIF PR workflow ([`docs/examples/github-action-veripr-pr.yml`](docs/examples/github-action-veripr-pr.yml)).

---

## Known Limitations

- **Single-Repo Diff Scope:** VeriPR inspects changed files and local callers within one repository; it does not execute distributed cross-microservice runtime tests.
- **Untrusted Remote Clones:** For security, `verify_patch_in_sandbox` runs syntax validation (`py_compile` / `node --check`) on cloned remote GitHub repos and skips executing arbitrary third-party `pytest` suites unless `VERIPR_SANDBOX_RUN_UNTRUSTED_TESTS=1` is explicitly set (reporting `partially_verified` transparently).
- **Cloud Rate Limits:** If Future AGI Turing API throttles (`429`), VeriPR degrades visibly to `partially_verified` local evaluation rather than failing silently or faking a Turing score; use `--require-turing` in strict CI pipelines.
- **Merged Multi-Bug Findings:** As surfaced honestly in our 6-PR E2E benchmark (`75.0%` atomic recall vs `100.0%` precision), fast flash-tier LLMs occasionally combine two adjacent bugs in the same function into a single finding.

---

## Documentation & License

- Full developer & IDE handoff guide: [`CONTEXT.md`](CONTEXT.md)
- Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
