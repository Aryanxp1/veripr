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
- **Local Studio:** run `veripr serve` and open `http://127.0.0.1:8787/studio` (`/benchmark` for live evaluations, `/observatory` for TrajectDB).
- **Cloud Blueprint:** deploy [`render.yaml`](render.yaml) on Render (`VERIPR_PUBLIC_DEPLOY=1`: auth required by default, `/api/docs` disabled, host mutations & sandbox execution disabled with HTTP `403`).

## Quick Start (3 Commands)

```bash
git clone https://github.com/Aryanxp1/veripr.git && cd veripr && python -m venv .venv && pip install -e ".[dev]"
veripr config set --preset gemini VERIPR_API_KEY=<your_key> FI_API_KEY=<fi_key> FI_SECRET_KEY=<fi_secret>
veripr review --repo . --mode auto   # or: veripr serve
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

> Optional trajectory layer (**TrajectDB** OTLP, SQL/ATQL, Observatory, and counterfactual branching) is documented in [`docs/trajectdb.md`](docs/trajectdb.md) with zero core code removed.

---

## Real 24 Public PR Benchmark (Strengthened: Full Checkouts · Validated Fix Diffs · 2× Repeated Runs)

Evaluated across **24 real merged public GitHub PRs** checked out at their **exact `bug_commit_sha`** (`24/24 full_commit`), scored identically for both systems against **independently extracted fix-PR diffs** (`24/24 ground_truth_validated` — source files, functions, hunk line ranges + keywords) on `gemini-3.5-flash-lite` ([`benchmarks/real_public_prs.json`](benchmarks/real_public_prs.json), [`benchmarks/public_pr_results.json`](benchmarks/public_pr_results.json)):

| System (`gemini-3.5-flash-lite`) | Checkouts | Bugs Found (mean ± std) | `pass@2` | False Alarms / run | Crash Errors | Total Tokens (2 runs) | Est. Cost (USD)* |
|---|---|---|---:|---:|---:|---:|---:|
| **VeriPR Full Agent (Strengthened · `afb03fe`)** | **24 / 24 full** | **`0.0 ± 0.0` (`0.0%`)** | `0 / 24` | **`0.5 ± 0.71`** | **`0.0`** | 591,406 (`574,652` in / `16,754` out) | **`$0.0642`** |
| **Plain Single-Prompt Baseline (`afb03fe`)** | Raw diff | **`0.0 ± 0.0` (`0.0%`)** | `0 / 24` | **`3.5 ± 0.71`** | `0.0` | 123,096 (`121,970` in / `1,126` out) | **`$0.0126`** |

\* *Published per-1M rates (`gemini-3.5-flash-lite`: `$0.10` input / `$0.40` output). Ground truth distinguishes auto-extracted fix-PR metadata ([`benchmarks/real_public_prs.json`](benchmarks/real_public_prs.json), `24/24` validated) from manual adjudications ([`benchmarks/adjudications.json`](benchmarks/adjudications.json), `5` adjudicated false negatives). Original repo tests in pinned `--network=none` per-project Docker images with fixture directories excluded ([`benchmarks/original_tests_results.json`](benchmarks/original_tests_results.json)): **`passed: 3`** (`werkzeug #1540`, `click #3126`, `attrs #1401`), **`failed: 1`** (`werkzeug #660`), `skipped_missing_deps: 4`, `skipped_timeout: 1`, `skipped_no_tests: 4`, `skipped_env_unsupported: 10`, `skipped_image_not_built: 1`.*

**Honest takeaway & progression ([full study](docs/future-agi-trace-study.md)):**
- Before our Future AGI trace-driven fixes (`e462f31`), VeriPR suffered **`2` crashes** (`DataDog #21294` `ValidationError`, `Hardonian/Foundry #18` Gemini `400 thought_signature`). After general fixes (`3a5145a`), crash errors dropped permanently to **`0`** across all 48 reviews in the 2×24 full-checkout run (`48/48` traces).
- Under the strict un-tuned fix-diff scorer, **VeriPR emitted `7×` fewer false alarms per run** (`0.5` vs `3.5`) at **`4.8×` more tokens / `5.1×` estimated cost**.
- Both systems scored `0/24` strictly (`marshmallow #1309` was actually detected by both on line `1033`, while the later fix PR drifted 23 lines to `1056-1062`; `Hardonian/Foundry #18` was caught & anchored by VeriPR then dropped by local `contradiction_detection` during Turing `429`; `dateutil #30` surfaced a real combined-citation parsing defect).

### Studio & Trace Screenshots

| Grounded Review & Check Labels | TraceAI Span Waterfall |
|---|---|
| ![VeriPR Studio Live Review](docs/screenshots/studio-live-review.png) | ![VeriPR Trace Waterfall](docs/screenshots/studio-trace-waterfall.png) |

## Verification & Tests

```bash
# Full suite: API security, IDOR, rate limits, fail-closed patch apply, live Docker & live TrajectDB
VERIPR_REQUIRE_LIVE_TRAJECTDB=1 pytest tests -v -rs

# Reproduce strengthened 24-PR full-checkout benchmark
veripr eval --public-prs --checkout-repos --run-original-tests --runs 2 --save-report
```

## Documentation

- **2–3 min judge demo script:** [`docs/demo-script.md`](docs/demo-script.md)
- **Future AGI trace study & full before/after progression:** [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md)
- **TrajectDB & Observatory guide:** [`docs/trajectdb.md`](docs/trajectdb.md)
- **Full CLI, providers, Render deploy & screenshots:** [`docs/extras.md`](docs/extras.md)

Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
