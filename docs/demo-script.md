# VeriPR — 2–3 Minute Judge Demo Script

> **Recorded Walkthrough Video:** [`docs/demo-video.mp4`](demo-video.mp4) (`2:15`, 1280×720 H.264)

A tight, verifiable walkthrough showing every security boundary, Future AGI trace/eval gate, fail-closed Docker sandbox check, TrajectDB KV-cache & branching analytics, and honest real-world benchmark.

## Pre-flight (10 seconds before presenting)

```bash
veripr doctor --probe     # Verifies version, LLM, Future AGI Turing/fallback, Docker, WebAuthn roots/CRLs, storage & TrajectDB
veripr trajectdb start    # Starts local TrajectDB engine (:4319) + Observatory gateway (:4318)
python start.py           # Auto-opens http://127.0.0.1:8787/studio (or double-click start.bat on Windows / ./start.sh on macOS & Linux)
```

> Or install a packaged desktop release (`VeriPR_0.4.2_x64-setup.exe` for Windows, `VeriPR_0.4.2_aarch64.dmg` for macOS Apple Silicon, or `veripr_0.4.2_amd64.deb` for Linux — all unsigned; OS warnings expected).

---

## 0:00–0:45 · Problem, Auth & Safe-by-Default Security

1. Open `http://127.0.0.1:8787/studio`.
2. Call out the core problem: AI PR reviewers hallucinate lines, miss team rules, silently pass when evaluators fail, break KV prompt caches mid-review, and propose unverified patches.
3. Point to the security defaults (verified in [`tests/test_api_security.py`](../tests/test_api_security.py) and [`tests/test_approval_security.py`](../tests/test_approval_security.py)):
   - Every `/api/*` endpoint supports multi-user token / signed HttpOnly cookie auth (`VERIPR_API_KEYS`), persistent SQLite session revocation (`revoked_sessions`), user-scoped `owner_id` isolation, and sliding-window `429` rate limits.
   - Step-up WebAuthn approvals support optional X.509 hardware attestation for **`packed` `x5c`**, **`fido-u2f`**, **`apple`** (`OID 1.2.840.113635.100.8.2`), and **`android-key`** (`OID 1.3.6.1.4.1.11129.2.1.17`) plus issuer-signed **CRL revocation checking** (`VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM`).
   - Public deployments (`VERIPR_PUBLIC_DEPLOY=1` / Render) lock down automatically (`401` unauth, `/api/docs` disabled, host mutations & unverified patch overrides blocked with `403`).

## 0:45–1:45 · Live Grounded Review, Triage Queue Workbench & Multi-Language Docker Sandbox

1. In Studio, choose **Explore sample**. Switch between the two findings and point out the cited observations and proposed changes. This is a read-only excerpt from a real Gemini review of the bundled orders example with local evaluation. It makes no model requests and cannot apply patches. For a fresh baseline and security branch, choose **Run live demo** with a configured provider. Start it before presenting if time is tight. Results and latency vary. If credits are exhausted, keep the recorded sample open and explain any unavailable checks.
2. Walk through the **Stitch Triage Queue Focus** 3-column workbench:
   - Point out the collapsible **PR Walkthrough** card (Merge Risk badge, Effort `N/5` dots, Resolution Progress Bar), the **Center Triage Queue** (`Verified Findings` with `J`/`K` stepping + **Quarantined** blocked hallucinations), and the **`View Full File Diff`** toggle in the Inspector.
   - Open the **Verification** tab to highlight the **`KV Cache Hit`** and **`Prefix Breaks`** tiles produced by VeriPR's strictly append-only prompt windowing.
   - Open a verified finding card, click an `[[obs-xxxxxx]]` citation badge to jump to the immutable tool evidence, and point out the explicit check label badge: **`check: turing`** (emerald), **`check: local fallback`** (amber, with visible `fallback_reason` on HTTP `429`), or **`check: unverified`** (red, fail-closed).
3. Show the sticky **Fail-Closed Gate Dock** at the bottom of the Inspector:
   - **Apply Patch** is disabled before approval **and** disabled until **Verify in Docker Sandbox** succeeds inside a hardened **`--network=none` secret-free Docker container** (`sandbox_mode='docker'`, `ran=true`, `ok=true`, `verification_status='verified'`).
   - Mention multi-language offline Docker regression & sandbox support (**Python, JS/TS, Go, and Rust**), with strict path/symlink checks and zero `--unsafe-paths`.
   - On a live review, try **Verify in Docker Sandbox**. If Docker is unavailable, show the locked Apply button. If verification passes, demonstrate the WebAuthn approval requirement. Keep the same tab open and leave the patch unapplied.

## 1:45–2:45 · TrajectDB Observatory, Owner-Scoped Analytics & Honest 24-PR Benchmark

1. Open **`http://127.0.0.1:8787/observatory`** (or `:4318`):
   - Highlight the animated magenta **Neural Matrix Banner**, select the latest run from the auto-loaded trace picker, and toggle **Waterfall / Tree** to inspect OpenTelemetry spans (`veripr.run`, `llm.agent_round` with serialized `input_text` for real `ANALYZE CACHE`, `tool.*`, `eval.finding`, `sandbox.verify.*`), **KV Prompt Cache** reuse, and one-click **`Replay from Step N`**.
   - Non-admins can use trace-specific queries on exclusively owned traces. Global queries and sync remain admin-only. See [owner-scoped queries](trajectdb.md#owner-scoped-queries).
   - Run a live SQL/ATQL query (`SHOW TREE`, `ANALYZE CACHE`, or `DIFF TRAJECTORIES`) in the line-numbered **SQL & ATQL Editor (`Ctrl+Enter`)** with **sortable result columns** and **`Export CSV`**, or trigger `veripr trajectdb demo` to watch real Copy-on-Write counterfactual branching (`default.md` vs `security_api.md` on `api/orders.py`).
2. Open `http://127.0.0.1:8787/benchmark`:
   - Keep **deterministic gate ablation** (`12/12 TP, 0/12 FP` verifying quarantine logic) clearly separate from **real public PR review recall** (`gemini-3.5-flash-lite`, identical `18.7k`-char initial PR context, `24/24` full-commit checkouts, `24/24` adjudicated):
     - **3×24 run (`v0.2.0` fresh, Run 3 hit Gemini 500 RPD quota):** VeriPR **`27.78%` all / `36.11%` succeeded-only** vs Plain Baseline **`9.72%` / `15.0%`**; `pass@3` **`12/24`** vs **`3/24`** (`28` live `turing` evals, `9` `local fallback`, `0` `unverified`).
     - **Error-free Runs 1–2 (`48/48` cases, `0` errors):** VeriPR **`37.50%` recall (`9.0 ± 1.41/24`), `86.11%` precision, `52.02%` F1** vs Baseline **`12.50%` (`3.0/24`), `75.00%` precision, `21.43%` F1**.
     - **Locked 2×24 (100% cov) & fresh 2×10:** `25.0% ± 5.9%` (`93.75%` prec) and `25.0% ± 7.07%` (`100.0%` prec, `0` FA), at ~3× token cost vs plain baseline.
     - **Paired offline Docker `fail->pass` proofs:** **`4/24`** (`werkzeug #1540`, `click #3126`, `attrs #1401`, `sympy #30882`).
3. Optional 15-second bonus: show [`docs/future-agi-trace-study.md`](future-agi-trace-study.md) for live `turing_flash` evals and trace-driven fixes.
