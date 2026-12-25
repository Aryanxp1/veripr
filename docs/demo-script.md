# VeriPR — 2–3 Minute Judge Demo Script

> **Recorded Walkthrough Video:** [`docs/demo-video.mp4`](demo-video.mp4) (`2:15`, 1280×720 H.264)

A tight, verifiable walkthrough showing every security boundary, Future AGI trace/eval gate, fail-closed Docker sandbox check, and honest real-world benchmark.

## Pre-flight (10 seconds before presenting)

```bash
veripr doctor --probe     # Verifies Gemini LLM, Future AGI Turing / rate-limit fallback, Docker & TrajectDB
veripr trajectdb start    # Starts local TrajectDB engine (:4319) + Observatory gateway (:4318)
python start.py           # Auto-opens http://127.0.0.1:8787/studio (or double-click start.bat on Windows / ./start.sh on macOS & Linux)
```

---

## 0:00–0:45 · Problem, Auth & Safe-by-Default Security

1. Open `http://127.0.0.1:8787/studio`.
2. Call out the core problem: AI PR reviewers hallucinate lines, miss team rules, silently pass when evaluators fail, and propose unverified patches.
3. Point to the security defaults (verified in [`tests/test_api_security.py`](../tests/test_api_security.py)):
   - Every `/api/*` endpoint supports multi-user token / signed HttpOnly cookie auth (`VERIPR_API_KEYS`), user-scoped SQLite `owner_id` isolation, and sliding-window `429` rate limits.
   - Public deployments (`VERIPR_PUBLIC_DEPLOY=1` / Render) lock down automatically (`401` unauth, `/api/docs` disabled, host mutations & unverified patch overrides blocked with `403`).

## 0:45–1:45 · Live Grounded Review, Triage Queue Workbench & Fail-Closed Docker Apply

1. From the **Review Inbox**, click **New Review** (or expand the Quick Review Bar) → **1-Click Vulnerable PR Demo** (note the live SSE **Cancel** control while a review is in flight).
2. Walk through the **Stitch Triage Queue Focus** 3-column workbench:
   - Point out the collapsible **PR Walkthrough** card (Merge Risk badge, Effort `N/5` dots, Resolution Progress Bar), the **Center Triage Queue** (`Verified Findings` with `J`/`K` stepping + **Quarantined** blocked hallucinations), and the **`View Full File Diff`** toggle in the Inspector.
   - Open a verified finding card, click an `[[obs-xxxxxx]]` citation badge to jump to the immutable tool evidence, and point out the explicit check label badge: **`check: turing`** (emerald), **`check: local fallback`** (amber, with visible `fallback_reason` on HTTP `429`), or **`check: unverified`** (red, fail-closed).
3. Show the sticky **Fail-Closed Gate Dock** at the bottom of the Inspector:
   - **Apply Patch** is disabled before approval **and** disabled until **Verify in Docker Sandbox** succeeds inside a hardened **`--network=none` secret-free Docker container** (`sandbox_mode='docker'`, `ran=true`, `ok=true`, `verification_status='verified'`).
   - Click **Approve** → **Verify in Docker Sandbox** (watch Docker strip `.git`/`.env`/keys and run tests offline) → **Apply Patch** unlocks (failed checks can **never** be overridden; unverified overrides require CLI/API audit reason ≥12 chars).

## 1:45–2:45 · TrajectDB Observatory, Counterfactual Branching & Honest 24-PR Benchmark

1. Open **`http://127.0.0.1:8787/observatory`** (or `:4318`):
   - Highlight the animated magenta **Neural Matrix Banner**, select the latest run from the auto-loaded trace picker, and toggle **Waterfall / Tree** to inspect OpenTelemetry spans (`veripr.run`, `llm.agent_round`, `tool.*`, `eval.finding`, `sandbox.verify.*`), **KV Prompt Cache** reuse, and one-click **`Replay from Step N`**.
   - Run a live SQL/ATQL query (`SHOW TREE`, `ANALYZE CACHE`, or `DIFF TRAJECTORIES`) in the line-numbered **SQL & ATQL Editor (`Ctrl+Enter`)** with **sortable result columns** and **`Export CSV`**, or trigger `veripr trajectdb demo` to watch real Copy-on-Write counterfactual branching (`default.md` vs `security_api.md` on `api/orders.py`).
2. Open `http://127.0.0.1:8787/benchmark`:
   - Scroll to **Real Public PR Benchmark (24 Full-Checkout PRs · Equivalent Inputs)** — point out **`24/24` full-commit checkouts**, **`24/24` manually adjudicated ground truth**, **`0` crash errors**, **`25.0%` adjudicated recall (`6/24`) vs `50.0%` Plain Baseline (`12/24`)**, **`2×` fewer false alarms (`2` vs `4` adjudicated; `4` vs `10` auto-fix-diff; `0` FA on dev)**, **`3` real bugs caught that Baseline missed**, honest cost tradeoff (`$0.0416` vs `$0.0163`), and **`4/24` paired offline Docker `fail->pass` proofs** (`werkzeug #1540`, `click #3126`, `attrs #1401`, `sympy #30882`).
3. Optional 15-second bonus: show [`docs/future-agi-trace-study.md`](future-agi-trace-study.md) for live `turing_flash` evals and trace-driven fixes.
