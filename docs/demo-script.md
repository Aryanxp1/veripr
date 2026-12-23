# VeriPR — 2–3 Minute Judge Demo Script

> **Recorded Walkthrough Video:** [`docs/demo-video.mp4`](demo-video.mp4) (`2:15`, 1280×720 H.264)

A tight, verifiable walkthrough showing every security boundary, Future AGI trace/eval gate, fail-closed Docker sandbox check, and honest real-world benchmark.

## Pre-flight (10 seconds before presenting)

```bash
veripr doctor --probe     # Verifies Gemini LLM, Future AGI Turing / rate-limit fallback, & TrajectDB
veripr trajectdb start    # Starts local TrajectDB engine (:4319) + Observatory gateway (:4318)
veripr serve              # Opens portal at http://127.0.0.1:8787
```

---

## 0:00–0:45 · Problem, Auth & Safe-by-Default Security

1. Open `http://127.0.0.1:8787/studio`.
2. Call out the core problem: AI PR reviewers hallucinate lines, miss team rules, silently pass when evaluators fail, and propose unverified patches.
3. Point to the security defaults (verified in [`tests/test_api_security.py`](../tests/test_api_security.py)):
   - Every `/api/*` endpoint supports multi-user token / signed HttpOnly cookie auth (`VERIPR_API_KEYS`), user-scoped SQLite `owner_id` isolation, and sliding-window `429` rate limits.
   - Public deployments (`VERIPR_PUBLIC_DEPLOY=1` / Render) lock down automatically (`401` unauth, `/api/docs` disabled, host mutations & unverified patch overrides blocked with `403`).

## 0:45–1:45 · Live Grounded Review, Explicit Check Labels & Fail-Closed Docker Apply

1. Click **+ New Review** → **1-Click Vulnerable PR Demo**.
2. Open a verified finding card:
   - Click an `[[obs-xxxxxx]]` citation badge to jump directly to the immutable tool evidence.
   - Point out the explicit per-finding check label badge: **`check: turing`** (emerald), **`check: local fallback`** (amber, with visible `fallback_reason` on HTTP `429`), or **`check: unverified`** (red, fail-closed).
3. Show the **fail-closed Apply Patch button**:
   - Disabled before approval **and** disabled until **Verify in Sandbox** succeeds inside a hardened **`--network=none` secret-free Docker container** (`sandbox_mode='docker'`, `ran=true`, `ok=true`, `verification_status='verified'`).
   - Click **Approve** → **Verify in Sandbox** (watch Docker strip `.git`/`.env`/keys and run tests offline) → **Apply Patch** unlocks (failed checks can **never** be overridden; unverified overrides require CLI/API audit reason ≥12 chars).

## 1:45–2:45 · Future AGI Traces, Honest 24-PR Benchmark & TrajectDB

1. Switch to the **Evidence / Trace Waterfall** tab inside the run to show OpenTelemetry spans (`veripr.review`, `llm.agent_round`, `tool.*`, `eval.finding` with `fi.eval.*` attributes, token counts, and estimated USD cost).
2. Open `http://127.0.0.1:8787/benchmark`:
   - Scroll to **Real Public PR Benchmark (24 Full-Checkout PRs · 2× Repeated Runs)** — point out **`24/24` full-commit checkouts**, **`24/24` independently validated fix-PR diffs**, **`0` crash errors** (down from `2` before our Future AGI trace-driven fixes), **`7×` fewer false alarms per run** than the plain single-prompt baseline (`0.5` vs `3.5`), **honest `0%` strict recall caveat** (`marshmallow #1309` line-drift + `4.8×` token cost), and live cost comparison (`$0.0642` vs `$0.0126`).
3. Optional 15-second bonus: show [`docs/future-agi-trace-study.md`](future-agi-trace-study.md) or run `veripr trajectdb demo` to watch live counterfactual rule branching (`default.md` vs `security_api.md`).
