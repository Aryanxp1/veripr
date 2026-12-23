<div align="center">

<img src="docs/assets/veripr-logo.svg" alt="VeriPR Logo" width="340" />

### Grounded PR Review & Fail-Closed Docker-Sandboxed Patch Agent

[![VeriPR CI](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Future AGI](https://img.shields.io/badge/Future%20AGI-TraceAI%20%2B%20Turing%20Evals-2BDE5E)](docs/future-agi-trace-study.md)
[![Docker Sandbox](https://img.shields.io/badge/Sandbox-Docker%20--network%3Dnone-2496ED?logo=docker&logoColor=white)](veripr/sandbox.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

**Future AGI Hacks — Track 02 (Engineering at Enterprise Scale)** · Author: [Aryan Vishwakarma](https://github.com/Aryanxp1)

</div>

---

## Problem

AI PR reviewers frequently waste engineer time by hallucinating line numbers or nonexistent APIs, ignoring team rules, proposing untested patches, and silently claiming checks passed when evaluators or test runners were unavailable.

**VeriPR** grounds every finding in immutable tool observations and verbatim diff quotes, labels every finding's check honestly as **`turing`**, **`local fallback`**, or **`unverified`**, runs candidate patch tests strictly inside a **secret-free, `--network=none` Docker container**, **blocks patch application unless Docker verification (`ran=true`, `ok=true`, `verified`) AND human approval both pass**, and locks down every API endpoint with authentication, user-scoped data, and rate limiting.

## Demo

- **2m15s walkthrough video:** [`docs/demo-video.mp4`](docs/demo-video.mp4) (1280×720 H.264, generated from live captures)
- **2–3 minute judge demo script:** [`docs/demo-script.md`](docs/demo-script.md)
- **Local Studio:** double-click `start.bat` (Windows), run `./start.sh` (macOS/Linux), or run `python start.py` to auto-open `http://127.0.0.1:8787/studio` (`/benchmark` for live evaluations, `/observatory` for TrajectDB).
- **Cloud Blueprint:** deploy [`render.yaml`](render.yaml) on Render (`VERIPR_PUBLIC_DEPLOY=1`: auth required by default, `/api/docs` disabled, host mutations & sandbox execution disabled with HTTP `403`).

## Quick Start

**Fastest way to open Studio (auto-opens browser, no `PYTHONPATH` needed):**

- **Windows:** double-click `start.bat` (or run `start.bat` in CMD / `.\start.bat` in PowerShell)
- **macOS / Linux:** `./start.sh` (or `python3 start.py`)

**CLI setup (3 commands):**

```bash
git clone https://github.com/Aryanxp1/veripr.git && cd veripr && python -m venv .venv && pip install -e ".[dev]"
veripr config set --preset gemini VERIPR_API_KEY=<your_key> FI_API_KEY=<fi_key> FI_SECRET_KEY=<fi_secret>
veripr review --repo . --mode auto   # or: python start.py / veripr serve --open
```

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

> **TrajectDB Trajectory Layer & Observatory ([`docs/trajectdb.md`](docs/trajectdb.md)):** Layered optionally on top of SQLite (gracefully offline-safe) to ingest full agent OTLP traces (`/v1/traces`), log HITL & Docker sandbox scores, query runs via read-only SQL & ATQL (`SHOW TREE`, `ANALYZE CACHE`, `DIFF TRAJECTORIES`), inspect spans in a Langfuse-style Waterfall/Tree Observatory (`/observatory` & `:4318`), and execute **real step-level Copy-on-Write counterfactual branching** (*"What would VeriPR have concluded with a different model or team rule set?"*).

---

## Studio & Observatory Workspace

- **VeriPR Studio (`/studio`):** Sidebar-driven workspace with a **Review Inbox** (`All` / `Needs Review` / `Clean`), 1-line Quick Review Bar, collapsible **PR Walkthrough** card (Merge Risk badge, Effort `N/5`, Resolution Progress), and a **2-pane split file-tree workbench** (`M`/`A`/`D` indicators, inline colored unified diff, `F` Focus Mode, `J`/`K` file stepping) plus human-gated Approve / Reject / Docker Verify / Apply Patch controls.
- **TrajectDB Observatory (`/observatory` & `:4318`):** Matching sidebar layout with auto-loaded trace picker, toggleable **Waterfall / Tree** span explorer, 4-tab **Span Inspector** (`Span Details` with one-click **`Replay from Step N`**, `Prompt Cache` reuse bar, `Replay Plan`, `Raw JSON`), read-only SQL/ATQL Console, and clickable Search & Cluster cards.

---

## Real 24 Public PR Benchmark (Equivalent Inputs · 24/24 Adjudicated · Independent Fresh Run)

Evaluated across **24 real merged public GitHub PRs** checked out at their **exact `bug_commit_sha`** (`24/24 full_commit`), where **both** VeriPR and the Plain Single-Prompt Baseline receive **equivalent PR context** (unified diff + `±60`-line surrounding `bug_commit_sha` file context, avg `18,699` chars) on **`gemini-3.1-flash-lite`** ([`benchmarks/real_public_prs.json`](benchmarks/real_public_prs.json), [`benchmarks/adjudications.json`](benchmarks/adjudications.json), [`benchmarks/public_pr_results.json`](benchmarks/public_pr_results.json); prior runs archived verbatim in [`benchmarks/public_pr_results_archive_e5a1f55.json`](benchmarks/public_pr_results_archive_e5a1f55.json) and [`benchmarks/public_pr_results_archive_afb03fe.json`](benchmarks/public_pr_results_archive_afb03fe.json)):

| System (`gemini-3.1-flash-lite`, 1×24 run\*\*) | Adjudicated (All 24) | Dev (12) / Held-Out (12) | Precision (Adj.) | False Alarms | Auto Fix-Diff (All 24) | Auto Precision / FA | Total Tokens | Est. Cost (USD)* |
|---|---|---|---:|---:|---|---|---:|---:|
| **VeriPR Full Agent** | **`6 / 24` (`25.0%`)** | **`4/12` (`33.33%`, 0 FA) / `2/12` (`16.67%`, 2 FA)** | **`75.0%`** | **`2`** | `4 / 24` (`16.67%`) | **`50.0%` / `4`** | 385,405 (`375,078` in / `10,327` out) | **`$0.0416`** |
| **Plain Baseline (Equivalent Inputs)** | **`12 / 24` (`50.0%`)** | **`6/12` (`50.0%`, 1 FA) / `6/12` (`50.0%`, 3 FA)** | **`75.0%`** | **`4`** | `6 / 24` (`25.0%`) | **`37.5%` / `10`** | 156,559 (`154,490` in / `2,069` out) | **`$0.0163`** |

\* *Published per-1M rates (`gemini-3.1-flash-lite`: `$0.10` input / `$0.40` output). Zero crash errors across all `24/24` reviews (`24/24` traces). All `11` evals in Run 1 transparently reported `check_label = "local fallback"` (finished at `13:43:25 UTC`, 21 seconds before Future AGI Turing's `13:43:46 UTC` daily quota reset); live `turing_flash` evidence (`6/6` E2E + `4` earlier benchmark evals) is documented in [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md).*

\*\* *`runs_requested = 2`, `runs_completed = 1`: Run 2 was stopped at PR `18/24` after >1 hour due to sequential Gemini call latency + background OTLP span export timeouts.*

**Honest takeaways ([full study & limitations](docs/future-agi-trace-study.md)):**
- **Plain Baseline out-recalled VeriPR on `gemini-3.1-flash-lite`:** With equivalent `±60L` surrounding file context, Plain Baseline achieved **2× higher adjudicated recall (`50.0%` vs `25.0%`)** at **`2.46×` fewer tokens** (`$0.0163` vs `$0.0416`). This is an honest tradeoff of VeriPR's strict multi-gate verification (anchoring + observation ledger + symbol checks + diff-proof fact-checking) — for example, `dateutil #30` was a genuine bug quarantined by `quarantined_fact_check`.
- **Where VeriPR improved and reduced noise:** VeriPR emitted **2× fewer false alarms** than Plain Baseline (`2` vs `4` adjudicated; `4` vs `10` auto-fix-diff), achieved **`0` false alarms on `dev`**, higher auto-fix-diff precision (`50.0%` vs `37.5%`), caught **`3` real bugs missed by Baseline** (`werkzeug #660`, `celery #8903` on held-out, `marshmallow #1309` on dev), improved recall over its own prior runs (`0%` → `18.75%` → `25.0%` adj; held-out `0%` → `8.34%` → `16.67%`), and reduced per-run tokens by **`-5.7%`** (`408.8k` → `385.4k`) after Round-2+ preseed compaction.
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

# Reproduce equivalent-input 24-PR full-checkout benchmark
veripr eval --public-prs --checkout-repos --runs 2 --save-report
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

- **2–3 min judge demo script:** [`docs/demo-script.md`](docs/demo-script.md)
- **Future AGI trace study & full before/after progression:** [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md)
- **TrajectDB & Observatory guide:** [`docs/trajectdb.md`](docs/trajectdb.md)
- **Full CLI, providers, Render deploy & screenshots:** [`docs/extras.md`](docs/extras.md)

Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
