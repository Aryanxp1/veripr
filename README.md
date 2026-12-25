<div align="center">

<img src="docs/assets/veripr-logo.svg" alt="VeriPR Logo" width="340" />

### Grounded PR Review & Fail-Closed Docker-Sandboxed Patch Agent

[![VeriPR CI](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml)
[![Target Release v0.2.0](https://img.shields.io/badge/Release-v0.2.0_(pending_tag)%20%7C%20latest%3A%20v0.1.0-0EA5E9)](https://github.com/Aryanxp1/veripr/releases)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Future AGI](https://img.shields.io/badge/Future%20AGI-TraceAI%20%2B%20Turing%20Evals-2BDE5E)](docs/future-agi-trace-study.md)
[![TrajectDB](https://img.shields.io/badge/TrajectDB-OTLP%20%2B%20ATQL%20%2B%20Branching-E11D48)](#trajectdb-integration-problem-usage--implementation)
[![Docker Sandbox](https://img.shields.io/badge/Sandbox-Docker%20--network%3Dnone-2496ED?logo=docker&logoColor=white)](veripr/sandbox.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

**Future AGI Hacks — Track 02 (Engineering at Enterprise Scale)** · Author: [Aryan Vishwakarma](https://github.com/Aryanxp1)

[How to Start](#how-to-start) · [Use Everywhere](#use-veripr-everywhere-github-action--mcp-server--vs-code--cursor) · [TrajectDB Integration](#trajectdb-integration-problem-usage--implementation) · [Studio Workspace](#studio-workspace) · [Security](#security--fail-closed-guarantees) · [24-PR Benchmark](#real-24-public-pr-benchmark-equivalent-inputs--2424-adjudicated--independent-fresh-run) · [Desktop & Mobile](#desktop--mobile-companion)

</div>

---

## Problem

AI PR reviewers frequently waste engineer time by hallucinating line numbers or nonexistent APIs, ignoring team rules, proposing untested patches, silently claiming checks passed when evaluators or test runners were unavailable, and leaving teams blind to *why* a multi-step review missed a bug or got quarantined.

**VeriPR** solves both sides of the problem:
1. **Zero-Hallucination Grounding & Fail-Closed Execution:** Grounds every finding in immutable tool observations (`[[obs-xxxxxx]]`) and verbatim diff quotes, labels every finding's check honestly as **`turing`**, **`local fallback`**, or **`unverified`**, runs candidate patch tests strictly inside a **secret-free, `--network=none` Docker container**, **blocks patch application unless Docker verification (`ran=true`, `ok=true`, `verified`) AND human approval both pass**, and locks down every API endpoint with authentication, user-scoped data, and rate limiting.
2. **Full-Lifecycle Trajectory Observability & Counterfactual Branching ([TrajectDB](#trajectdb-integration-problem-usage--implementation)):** Records every LLM round, tool observation, eval verdict, HITL approval, and Docker sandbox check in **TrajectDB** via OTLP, lets engineers query agent failures in **SQL + ATQL**, and genuinely **branches from any step** to re-run with a different model, prompt, or team ruleset.

## Demo

- **Releases:** Latest published release is [`v0.1.0`](https://github.com/Aryanxp1/veripr/releases/tag/v0.1.0) (Windows installer & Android JS bundle). The GitHub Action (`action.yml`), MCP server (`veripr mcp`), VS Code extension (`veripr-vscode-0.2.0.vsix`), debug-signed Android APK, and security hardening ship on `main` / upcoming **`v0.2.0`** tag (not yet published — Windows installer is unsigned / SmartScreen prompts; Android APK is debug-signed for sideloading).
- **2m15s walkthrough video:** [`docs/demo-video.mp4`](docs/demo-video.mp4) (1280×720 H.264, generated from live captures)
- **2–3 minute judge demo script:** [`docs/demo-script.md`](docs/demo-script.md)
- **Local Web Routes:** `/studio` (PR Review Workbench), `/observatory` (TrajectDB Waterfall & SQL/ATQL), `/benchmark` (24-PR Eval & Docker Proofs)
- **Cloud Blueprint:** [`render.yaml`](render.yaml) is **demo-only ephemeral** (Render Free `/tmp` storage, wiped on restart/redeploy). For durable single-instance cloud hosting with a mounted Persistent Disk, use [`render.persistent.yaml`](render.persistent.yaml) — see [`docs/deployment-persistence.md`](docs/deployment-persistence.md). (`VERIPR_PUBLIC_DEPLOY=1`: auth required by default, `/api/docs` disabled, host mutations & sandbox execution disabled with HTTP `403`).

---

## How to Start

### Option 1 — Download the Windows Desktop App (Zero Setup)

Download `VeriPR_0.1.0_x64-setup.exe` from [**Releases → `v0.1.0`**](https://github.com/Aryanxp1/veripr/releases/tag/v0.1.0). It bundles the React Studio UI and a loopback-only (`127.0.0.1`) Python sidecar with a built-in first-run setup wizard.

### Option 2 — One-Click Local Studio from Source (Recommended for Judges)

**1. Clone the repository & configure keys** (Gemini, OpenRouter, Groq, or OpenAI + optional Future AGI keys):

```bash
git clone https://github.com/Aryanxp1/veripr.git
cd veripr
cp .env.example .env   # then add VERIPR_API_KEY (and optional FI_API_KEY / FI_SECRET_KEY)
```

*(Or configure via CLI after install: `veripr config set --preset gemini VERIPR_API_KEY=<key> FI_API_KEY=<fi_key> FI_SECRET_KEY=<fi_secret>`.)*

**2. Launch VeriPR Studio (auto-wires `.venv`, installs missing deps, auto-opens browser):**

| Platform | Command / Action |
|---|---|
| **Windows (Explorer)** | Double-click **`start.bat`** |
| **Windows (CMD)** | `start.bat` |
| **Windows (PowerShell)** | `.\start.bat` |
| **macOS / Linux** | `./start.sh` |
| **Any OS (Python 3.11+)** | `python start.py` |

VeriPR automatically resolves `.venv` packages (no manual `PYTHONPATH` or venv activation required), falls back cleanly if `~/.veripr` isn't writable, reuses an already-running instance or picks a free port if `8787` is busy, and opens **`http://127.0.0.1:8787/studio`** once `/api/health` is ready.

### Option 3 — CLI Workflow & TrajectDB Observatory

```bash
# Optional manual editable install with dev & TrajectDB SDK extras
python -m venv .venv && pip install -e ".[dev,trajectdb]"

# Verify LLM, Future AGI, Docker & TrajectDB health
veripr doctor --probe

# Run a grounded PR review on local changes or a GitHub PR
veripr review --repo . --mode auto
veripr review --pr owner/repo#123

# Start TrajectDB (:4319) + Observatory UI (:4318) and run the counterfactual demo
veripr trajectdb start
veripr trajectdb demo

# Start Studio directly from the CLI
veripr serve --open
```

---

## Use VeriPR Everywhere (GitHub Action · MCP Server · VS Code / Cursor)

The same grounded, fail-closed engine plugs directly into where you already code and merge — no separate tab required:

### 1. GitHub Action (`action.yml`) + `pre-commit` Hooks
Automatically diffs the full multi-commit PR SHA range (3-dot `merge-base(base, head)..head`, auto-fetching missing SHAs on shallow checkouts), writes a GitHub Job Step Summary (`--step-summary`), uploads SARIF 2.1.0 to Code Scanning, and posts verified findings as PR comments (`--ci-verified`). *(Ships on `main` / upcoming `v0.2.0` tag — use `@main` until `v0.2.0` is published.)*

```yaml
# .github/workflows/veripr.yml
name: VeriPR Review
on: [pull_request]
permissions:
  contents: read
  pull-requests: write
  security-events: write
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: Aryanxp1/veripr@main # switch to @v0.2.0 once tagged
        with:
          api-key: ${{ secrets.VERIPR_API_KEY }}
          fi-api-key: ${{ secrets.FI_API_KEY }}
          fi-secret-key: ${{ secrets.FI_SECRET_KEY }}
          fail-on: high
          upload-sarif: "true"
          post-pr-comment: "true"
```

```bash
# Install local pre-commit hook (honors core.hooksPath & worktrees; binary-safe backup & --uninstall)
veripr install-hook --repo . --fail-on high
```
Also compatible with [`.pre-commit-hooks.yaml`](.pre-commit-hooks.yaml) (`veripr-staged` and `veripr-staged-critical`).

### 2. Local MCP Server (`veripr mcp`) — Claude Code, Cursor, VS Code, Codex & Antigravity
Zero-dependency JSON-RPC stdio server with **stdout frame isolation** (redirects library prints to `stderr`), exposing **8 real fail-closed tools** with official MCP **`annotations`** (`veripr_status`, `veripr_review_diff`, `veripr_get_evidence`, `veripr_verify_patch_docker`, `veripr_decide_finding`, `veripr_apply_patch`, `veripr_trajectdb_query`, `veripr_branch_review`), **Resources** (`veripr://health`, `veripr://runs/recent`, `veripr://runs/{run_id}`), and **Prompts** (`pre_pr_audit`, `security_counterfactual`). **Server-side human-auth invariant:** `veripr_decide_finding` only records an automated recommendation — independent human approval in Studio, VS Code/Cursor, Mobile Companion, or `veripr decide` CLI is required before `veripr_apply_patch` can run.

```bash
# Print ready-to-paste config for your agent
veripr mcp config --client cursor     # or: claude | vscode | codex | antigravity | all
```

### 3. VS Code & Cursor Extension ([`vscode-extension/`](vscode-extension/))
Shows verified findings as inline squigglies, a **Sidebar Findings Tree** (with inline actions and a **Quarantined / Blocked Hallucinations** folder), a **Stitch dark-theme Finding Inspector Webview**, **Inline Markdown Hover** (escaped & command-restricted), **Quick Fix Lightbulb (`CodeActionProvider`)**, and inline **CodeLens** actions (`Approve` → `Verify in Docker` → `Apply Fix`, strictly locked until both checks pass).

```bash
cd vscode-extension && npm ci && npm run compile && npm test
# Install packaged veripr-vscode-0.2.0.vsix via Extensions → "Install from VSIX..."
```

> Full inputs/outputs, MCP tool annotations, resources, prompts, and VS Code setup: [`docs/integrations.md`](docs/integrations.md).

---

## Security & Fail-Closed Guarantees

1. **Authenticated, User-Scoped API & Multi-Tenant TrajectDB Isolation (`veripr/security.py`, `veripr/server.py`):** Supports multi-user `VERIPR_API_KEYS` (JSON or `user:tok,...`), `VERIPR_ACCESS_TOKEN`, signed HttpOnly `veripr_session` cookies (`/api/auth/login`, `/api/auth/logout`, `/api/auth/me`), SQLite `owner_id` isolation across runs/feedback/exports/compare (zero cross-user IDOR), and sliding-window `429` rate limits (`auth`, `expensive`, `mutation`, `read`). Global TrajectDB endpoints (`POST /api/trajectdb/sync`, `POST /api/trajectdb/query`, `POST /api/trajectdb/start`, `/api/v1/*`) are **admin-only** on public and multi-tenant deployments until owner-scoped trace access is enforced; `sync_all_runs` also enforces `owner_id` filtering (`tests/test_trajectdb_multitenant.py`).
2. **Docker-Only Secret-Free Sandbox (`veripr/sandbox.py`):** Executes tests strictly inside `--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true --pids-limit=128 --memory=512m --cpus=1` against a secret-free staged copy (stripping `.git`, `.env`, `*.pem`, keys) with stripped client env. Marks patches **`unverified`** when Docker is unavailable — never executes on the host.
3. **Fail-Closed Patch Application (`veripr/github_bridge.py`):** `apply_approved_patch` refuses any patch unless `status == "verified"`, `human_decision == "approved"`, single-target validation passes, AND `sandbox_verification` satisfies `sandbox_mode == "docker"`, `ran == True`, `ok == True`, `verification_status == "verified"`. Failed sandbox checks **cannot** be overridden. Non-failed unverified/partial patches allow an explicit audited override only locally (`--override-unverified --override-reason "<≥12 chars>"`, forbidden on public deploys).

---

## Architecture

<p align="center">
  <img src="docs/assets/veripr-architecture.svg" alt="VeriPR Grounded Verification Architecture" width="100%" />
</p>

### 4-Layer Anti-Hallucination & Verification Pipeline

1. **Observation Ledger (`[[obs-xxxxxx]]`):** Every `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, and `inspect_python_symbols` call mints an immutable observation ID. Findings or summaries missing valid citations are blocked (`quarantined_citation`).
2. **Deterministic Quote Anchoring:** Models never guess line numbers. Quoted `existing_code` is matched verbatim across added diff lines, full files, deleted old-side hunks, and unique cross-file locations (`quarantined_ungrounded`).
3. **Future AGI Evals with Explicit Check Labels:** Runs `groundedness` and `is_factually_consistent` on Future AGI `turing_flash` alongside symbol and omission-contradiction guards (`quarantined_eval`). Every finding carries an explicit label across CLI, HTML, SARIF, OTel spans (`fi.eval.*`), and Studio UI:
   - **`turing`** — scored by live Future AGI Turing cloud evaluation.
   - **`local fallback`** — scored by local heuristics (missing keys or Turing HTTP `429` with parsed `reset_at` & cooldown).
   - **`unverified`** — evaluator errored or unavailable (fails closed: `passed=False`).
4. **Diff-Proof Fact-Checker & Docker-Only Sandbox:** Conservative diff-proof filtering (`quarantined_fact_check`), followed by network-isolated Docker testing and fail-closed human-approved patch application.

---

## TrajectDB Integration: Problem, Usage & Implementation

### Why TrajectDB? (The Problem It Solves)

A multi-round PR review agent is a stateful execution graph — not a single prompt/response row:
- **Flat logs hide causal failures:** When a finding is missed or quarantined (`quarantined_ungrounded`, `quarantined_eval`, `quarantined_fact_check`), storing only the final JSON hides *which tool read, prompt round, or evaluator step caused the divergence*.
- **Testing fixes is slow & destructive:** Checking *"Would stricter security rules or a different model have caught this SQL injection?"* normally forces re-running the entire review from scratch with no structural diff between runs.
- **No visibility into prompt cache reuse or HITL outcomes:** Teams cannot query across runs to see which models waste tokens, which rules trigger human rejections, or which patches pass Docker sandboxing.

**VeriPR layers [TrajectDB](https://github.com/future-agi/trajectdb) directly on top of SQLite — zero rewrite, offline-safe (`trajectdb_synced: false` when offline) — turning every PR review into a queryable, branchable, diffable agent trajectory.**

### How TrajectDB Is Used in VeriPR

1. **Complete PR-Review Lifecycle Capture (OTLP `/v1/traces` + Scores):** Every `veripr.run` exports linked spans (`trace_id`, `run_id`, `parent_run_id`, `branch_name`, `branch_from_step`) covering rule matching, tool calls (`inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`), LLM rounds, quote anchoring, Future AGI Turing evals, diff-proof fact-checking, Docker sandbox runs, and human-in-the-loop decisions (`approved`, `rejected`, `applied`) logged as queryable TrajectDB scores.
2. **Behavioral Debugging via Read-Only SQL & ATQL:** Engineers query across all past runs directly from the Studio/Observatory SQL Console or CLI using a strict read-only SQL/ATQL validator (blocking mutations, comments, and multi-statements):
   - `SHOW TREE '<trace_id>'` & `SHOW TIMELINE '<trace_id>'` — inspect exact call hierarchy and step latency.
   - `ANALYZE CACHE '<trace_id>'` — measure shared-prefix KV prompt cache reuse across review rounds.
   - `DIFF TRAJECTORIES '<base_trace>' VS '<branch_trace>'` — Merkle DAG structural diff between a base run and a counterfactual branch.
   - Standard `SELECT` analytics over `spans` and `scores` (model latency, token totals, quarantine rates, HITL acceptance).
3. **Genuine Step-Level Counterfactual Branching (Not Fake Replay):** From any checkpoint step (`GUARDRAIL`, `LLM`, `TOOL`), VeriPR creates a **Copy-on-Write TrajectDB branch** (`cf/...`) and **actually re-runs `VeriPRAgent.branch_review()`** from that checkpoint using a different model, prompt, or team ruleset (`default.md` vs `security_api.md`). Includes a 1-click live demo answering: *"What would VeriPR have concluded on `api/orders.py` using `security_api.md` instead of `default.md`?"*
4. **TrajectDB Observatory UI (`/observatory` & `:4318`):** A Langfuse-style master-detail inspector built in VeriPR's inverted crimson-magenta theme featuring the restored animated magenta **Neural Matrix Banner**, an auto-loaded trace picker, toggleable **Waterfall / Tree** view, 4-tab **Span Inspector** (`Span Details` with one-click **`Replay from Step N`**, `Prompt Cache` reuse bar, `Replay Plan`, `Raw JSON`), a line-numbered **SQL & ATQL Query Editor (`Ctrl+Enter`)** with **sortable result columns** and **`Export CSV`**, and clickable Search & Cluster cards.

<p align="center">
  <img src="docs/assets/veripr-trajectdb-flow.jpg" alt="How VeriPR Uses TrajectDB — Capture, Query, Branch & Verify" width="100%" />
</p>

### Implementation Architecture

| Component | Source File | What It Implements |
|---|---|---|
| **Trajectory Layer & SQL Guard** | [`veripr/trajectory.py`](veripr/trajectory.py) | `VeriPRTrajectLayer` (OTLP/span ingestion, HITL & sandbox score logging, `validate_readonly_sql`, SQL/ATQL presets, `get_timeline`, `diff_trajectories`, CoW branch management, live `run_counterfactual_demo`, binary lifecycle manager). |
| **Step-Level Agent Branching** | [`veripr/agent.py`](veripr/agent.py) | Records replayable `StepCheckpoint` snapshots during review and runs genuine mid-step `VeriPRAgent.branch_review()` executions with overridden models, prompts, or team rulesets. |
| **Dual OTLP Telemetry** | [`veripr/telemetry.py`](veripr/telemetry.py) | Routes OpenTelemetry spans concurrently to Future AGI `traceAI` cloud and local TrajectDB `/v1/traces` (`refresh_trajectdb_exporter`). |
| **Observatory Gateway Proxy** | [`veripr/observatory_proxy.py`](veripr/observatory_proxy.py) | Runs the TrajectDB Rust engine (`:4319`) behind VeriPR's Observatory gateway (`:4318`), serving the custom UI while transparently proxying OTLP and `/api/v1/*`. |
| **Observatory & Trajectory UI** | [`frontend/src/pages/ObservatoryPage.tsx`](frontend/src/pages/ObservatoryPage.tsx) | Left-sidebar Observatory with auto-loaded trace picker, Waterfall/Tree latency explorer, 4-tab Span Inspector, SQL/ATQL Console, Branch Diffs, and Search & Clusters. |
| **Multi-Tenant Security Guards** | [`veripr/server.py`](veripr/server.py) | Enforces `owner_id` filtering on `sync_all_runs` and locks global TrajectDB endpoints (`/api/trajectdb/sync`, `/query`, `/start`, `/api/v1/*`) to admin-only on public/multi-tenant deployments. |
| **Binary-Backed Live CI** | [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`tests/test_trajectdb.py`](tests/test_trajectdb.py) | Downloads the SHA256-verified Linux `trajectdb` binary in CI and runs `VERIPR_REQUIRE_LIVE_TRAJECTDB=1` tests verifying OTLP ingest, SQL/ATQL queries, HITL scores, step branching, and multi-tenant isolation (`tests/test_trajectdb_multitenant.py`) with zero skips. |

```bash
# Start TrajectDB Rust engine (:4319) + VeriPR Observatory gateway (:4318)
veripr trajectdb start

# Run the live counterfactual demo (default.md vs security_api.md on api/orders.py)
veripr trajectdb demo

# Query trajectories in read-only SQL / ATQL
veripr trajectdb query "SELECT model, conversation_id AS branch, COUNT(*) AS spans FROM spans GROUP BY model, branch"
veripr trajectdb query "SHOW TREE"

# Branch any existing run from step N with a different ruleset or model
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md
```

| Studio Trajectory Explorer & Counterfactual Branching | TrajectDB Observatory (`:4318` & `/observatory`) |
|---|---|
| ![VeriPR Trajectory Explorer](docs/screenshots/studio-trajectory-explorer.png) | ![TrajectDB Observatory UI](docs/screenshots/trajectdb-observatory-4318.png) |

> Full TrajectDB setup, binary installation, and endpoint reference: [`docs/trajectdb.md`](docs/trajectdb.md).

---

## Studio Workspace

- **VeriPR Studio (`/studio`) — Stitch Triage Queue Focus Workbench:** A 3-column triage workspace modeled on CodeRabbit and Graphite:
  - **Left Navigation Sidebar:** `Review Inbox` (`All` / `Needs Review` / `Clean`), `TrajectDB`, and `Benchmarks`, plus live Turing and Docker status pills.
  - **Center Triage Queue:** Prioritized **Verified Findings** with `J`/`K` keyboard stepping alongside a **Quarantined** group of blocked hallucinations (missing citations, quote mismatches, eval/fact-check failures).
  - **Right Finding Inspector:** Displays the verbatim quoted code vs proposed patch diff, clickable `[[obs-xxxxxx]]` evidence, a **`View Full File Diff`** toggle, a collapsible **PR Walkthrough** card (Merge Risk badge, Effort `N/5`, Resolution Progress), an in-flight SSE **Cancel** control, and a sticky **Fail-Closed Gate Dock** (`Approve` → `Verify in Docker Sandbox` → locked `Apply Patch`).

---

## Real 24 Public PR Benchmark (Equivalent Initial Inputs · 24/24 Adjudicated · 3 Independent Runs)

Evaluated across **3 independent runs of 24 real merged public GitHub PRs** checked out at their **exact `bug_commit_sha`** (`24/24 full_commit`) on **`gemini-3.5-flash-lite`**, with **identical initial `18,698.7`-char PR context bundles** (`raw_diff` capped at `16,000` chars + `±60`-line surrounding file context capped at `12,000` chars, `initial_context_identical: true`) — while disclosing compute asymmetry (Plain Baseline is single-prompt; VeriPR has on-demand repo tools `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`, up to `5` rounds, and uses `2.73×` total tokens / `1.86×` estimated cost). Archives preserved verbatim: [`public_pr_results_archive_afb03fe.json`](benchmarks/public_pr_results_archive_afb03fe.json), [`public_pr_results_archive_e5a1f55.json`](benchmarks/public_pr_results_archive_e5a1f55.json), and [`public_pr_results_archive_0ce001f.json`](benchmarks/public_pr_results_archive_0ce001f.json) (`gemini-3.1-flash-lite`).

| System (`gemini-3.5-flash-lite`, **all 3×24 runs**\*\*) | Adjudicated Found (mean ± std, var) | Recall (mean ± std) | Precision (mean ± std) | F1 (mean ± std) | False Alarms / run | Dev (12) / Held-Out (12) | `pass@3` | Total Tokens (3 runs) | Est. Cost (USD)* |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|
| **VeriPR Full Agent** | **`6.0 ± 1.73`** (`var 3.0`) | **`25.0% ± 7.22%`** | **`89.17% ± 10.10%`** | **`38.83% ± 9.76%`** | **`0.67 ± 0.58`** | `30.55%` / `19.44%` | **`10/24` (`41.67%`)** | 1,317,707 (`1,250,118` in / `67,589` out) | **`$0.1520`** |
| **Plain Baseline (Identical Initial Input)** | **`4.0 ± 1.73`** (`var 3.0`) | **`16.67% ± 7.22%`** | **`72.62% ± 28.64%`** | **`25.08% ± 5.65%`** | **`3.0 ± 4.36`** | `27.78%` / `5.56%` | **`6/24` (`25.0%`)** | 482,416 (`370,500` in / `111,916` out) | **`$0.0818`** |

| Error-Free Runs 1–2 Subset (`0` errors on both systems) | Adjudicated Found | Recall | Precision | F1 | False Alarms / run | Total Tokens (2 runs) | Est. Cost (USD)* |
|---|---:|---:|---:|---:|---:|---:|---:|
| **VeriPR Full Agent** (Run 2: `7/24`, `100.0%` prec, `0` FA) | **`7.0 ± 0.00 / 24`** | **`29.17%`** | **`93.75%`** | **`44.45%`** | **`0.5 ± 0.71`** | 1,099,990 | **`$0.1274`** |
| **Plain Baseline** (Run 1: `6/24`, `8` FA · Run 2: `3/24`, `1` FA) | **`4.5 ± 2.12 / 24`** | **`18.75%`** | **`58.93%`** | **`26.50%`** | **`4.5 ± 4.95`** | 417,914 | **`$0.0752`** |

\* *Published per-1M rates (`gemini-3.5-flash-lite`: `$0.10` input / `$0.40` output). **Eval check labels across all 3 runs (`eval_labels_total`):** **`21` live Future AGI `turing`**, **`8` `local fallback`**, **`0` `unverified`** (legacy auto fix-diff mean across 3 runs: VeriPR `4.67 ± 1.53` found, `69.4%` prec, `2.0` FA vs Plain Baseline `1.0 ± 1.73` found, `7.14%` prec, `7.0` FA).*

\*\* *`runs_requested = 3`, `runs_completed = 3` (`24/24` cases each): Runs 1 & 2 completed with **`0` errors**. Run 3 hit a Gemini free-tier `HTTP 429` burst mid-run (`11/24` VeriPR errors, `13/24` Baseline errors); all Run 3 failures are kept honestly inside the 3-run aggregate above rather than dropped.*

**Honest takeaways ([full study & limitations](docs/future-agi-trace-study.md)):**
- **Stronger precision, lower noise, and higher F1 on `gemini-3.5-flash-lite`:** Across all 3 runs (including Run 3's 429 burst), VeriPR beat Plain Baseline on adjudicated recall (`25.0%` vs `16.67%`), precision (`89.17%` vs `72.62%`, `4.5×` fewer false alarms: `0.67` vs `3.0`/run), F1 (`38.83%` vs `25.08%`), held-out recall (`19.44%` vs `5.56%`), and `pass@3` (`10/24` vs `6/24`) with **`21` live `turing` evals** (`0` unverified). On the 2 error-free runs, VeriPR hit **`7/24` both times** with **`93.75%` precision** (`100%` in Run 2).
- **Real costs, variance, and prior-model reversal kept visible:** VeriPR uses **`2.73×` more tokens** (`1.86×` estimated cost) due to multi-round repo tool calls, hit a `consistent_bugs_found` of `2/24` across all 3 runs (due to Run 3's 429 errors + LLM nondeterminism), and on the earlier single-run [`gemini-3.1-flash-lite` archive](benchmarks/public_pr_results_archive_0ce001f.json), Plain Baseline **out-recalled** VeriPR (`12/24` vs `6/24`, `$0.0163` vs `$0.0416`) while emitting `2×` more false alarms (`4` vs `2`). Strict grounding also still drops valid bugs that Plain Baseline catches (`dateutil #30`: `0/3` VeriPR vs `3/3` Baseline; `marshmallow #1309`: `1/3` vs `3/3`).
- **Paired buggy-vs-fixed offline Docker tests ([`benchmarks/original_tests_results.json`](benchmarks/original_tests_results.json), overlaid live in `BenchmarkPage`):** Executed live under `--network=none` using identical pinned images and commands (`0` unbuilt images, `0` checkout failures): **`fail->pass: 4`**, **`fail->fail: 1`** (`werkzeug #660`), **`unsupported: 10`**, **`no_regression_tests: 4`**, **`skipped_missing_deps: 4`**, **`skipped_timeout: 1`**:
  1. `pallets/werkzeug #1540` — `veripr-bench-werkzeug:py312` (`-k test_non_hashable_exception tests/test_debug.py`, `rc 1 -> 0`)
  2. `pallets/click #3126` — `veripr-bench-click:py312` (`tests/test_shell_completion.py`, `rc 1 -> 0`)
  3. `python-attrs/attrs #1401` — `veripr-bench-attrs:py312` (`-k test_hook_generator tests/test_hooks.py`, `rc 1 -> 0`)
  4. `sympy/sympy #30882` — `veripr-bench-sympy:py312` (`-k "test_monotonic_sign_discontinuous_integer_domain or test_monotonic_sign_safe_functions or test_linear_coeffs" sympy/core/tests/test_exprtools.py sympy/solvers/tests/test_solveset.py`, `rc 1 -> 0`)

### Studio & Trace Screenshots

| Grounded Review & Check Labels | TraceAI Span Waterfall |
|---|---|
| ![VeriPR Studio Live Review](docs/screenshots/studio-live-review.png) | ![VeriPR Trace Waterfall](docs/screenshots/studio-trace-waterfall.png) |

## Verification & Tests

```bash
# Full suite: API security, IDOR, rate limits, fail-closed patch apply, live Docker & live TrajectDB
VERIPR_REQUIRE_LIVE_TRAJECTDB=1 pytest tests -v -rs

# Reproduce paired buggy-vs-fixed offline Docker test audit (requires Docker Desktop)
python scripts/build_bench_docker_images.py
python scripts/run_original_tests_audit.py

# Reproduce equivalent-input 24-PR full-checkout benchmark (3 independent runs)
veripr eval --public-prs --checkout-repos --runs 3 --workers 4 --save-report
```

## Desktop & Mobile Companion

VeriPR runs as a hybrid desktop + cloud control plane + mobile product around the **same agent engine** (zero duplicated review logic — see [`docs/hybrid-architecture.md`](docs/hybrid-architecture.md)):

- **Windows Desktop (`desktop/` + `veripr/sidecar_main.py`):** Tauri 2 shell bundling the React portal and a loopback-only (`127.0.0.1`) PyInstaller sidecar protected by an ephemeral `X-VeriPR-Token`, Windows DPAPI secret storage, dependency detection, and a first-run Setup & Device Pairing wizard.
- **Cloud Control Plane (`veripr/control_plane.py`, `veripr/device_bridge.py`, `veripr/remote_worker.py`):** Device pairing with single-use codes and SHA-256 hashed tokens, outbound-only WSS bridge (no arbitrary shell execution; `allowed_repos` enforced; remote `apply_patch` hard-locks `allow_unverified_override=False`), isolated ephemeral GitHub PR worker, and Expo push notifications.
- **Mobile Companion (`mobile/`):** Expo React Native app (Android-first, iOS-compatible) with `expo-secure-store`, device pairing, job launch/progress, findings with explicit `turing` / `local fallback` / `unverified` check labels, evidence excerpts, Approve/Reject, Docker verify, and fail-closed gated Apply Patch.

```bash
# Build Windows PyInstaller sidecar & Tauri 2 NSIS installer
python scripts/generate_desktop_icons.py
python scripts/build_sidecar.py --skip-frontend
cd desktop && npm install && npm run tauri:build

# Verify mobile companion (Android/iOS)
cd mobile && npm install && npm run typecheck && npm test && npx expo export --platform android
```

## Documentation

- **Everyday Integrations (GitHub Action, `pre-commit`, MCP Server & VS Code / Cursor):** [`docs/integrations.md`](docs/integrations.md) · [`vscode-extension/README.md`](vscode-extension/README.md)
- **2–3 min judge demo script:** [`docs/demo-script.md`](docs/demo-script.md)
- **TrajectDB & Observatory guide:** [`docs/trajectdb.md`](docs/trajectdb.md)
- **Hybrid Desktop, Cloud Control Plane & Mobile architecture:** [`docs/hybrid-architecture.md`](docs/hybrid-architecture.md)
- **Future AGI trace study & full before/after progression:** [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md)
- **Full CLI, providers, Render deploy & screenshots:** [`docs/extras.md`](docs/extras.md)

Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
