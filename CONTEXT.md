# VeriPR — Engineering & IDE Handoff Context

This document provides complete project context for continuing development or deploying **VeriPR** (`https://github.com/Aryanxp1/veripr`) in a new IDE/agent session.

---

## 1. Project Identity
- **Name:** VeriPR — Grounded Enterprise PR Review & Safe-Patch Agent
- **Author:** Aryan Vishwakarma (`Aryanxp1`) · **License:** MIT ([`LICENSE`](LICENSE))
- **Track:** Track 02 — Engineering at Enterprise Scale (`Future AGI Hacks`) + TrajectDB Side Quest
- **Current `main` Status:** All 18 pytest tests pass (`tests/test_*.py`), TypeScript (`tsc --noEmit`) & Vite production build pass, pre-built SPA assets live in `veripr/web/`.

---

## 2. Core Architecture & Request Flows

### Multi-Layer Verification Pipeline
1. **Rule Matching ([`veripr/rules.py`](veripr/rules.py)):** Deterministic path glob rules from `.veripr/rules.json` + automatic content-sniffer upgrading auth/SQL/API diffs to `security_api.md`.
2. **Grounded Agent Loop ([`veripr/agent.py`](veripr/agent.py), [`veripr/tools.py`](veripr/tools.py)):** OpenAI-compatible tool-calling agent (`inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`, `submit_finding`, `task_done`).
   - Preserves Gemini 3.x `extra_content.google.thought_signature` across tool-calling turns.
   - `OpenAIChatBackend` automatically routes `provider/model` or `:free` models directly to `VERIPR_FALLBACK_*` (e.g. OpenRouter) if primary endpoint is Google Gemini, plus transient retry/failover on `429/502/503/504`.
3. **4-Layer Hallucination Quarantine Gate ([`veripr/anchor.py`](veripr/anchor.py), [`veripr/evaluation.py`](veripr/evaluation.py)):**
   - **Citation Gate:** Requires real `[[obs-xxxxxx]]` IDs minted by `ObservationLedger` in this run.
   - **Quote Anchor Gate:** Resolves `existing_code` deterministically across new-side hunks, full files, old-side deleted hunks, or unique cross-file locations (1 focused LLM relocation retry max before quarantining as `quarantined_ungrounded`).
   - **Future AGI Eval + Deterministic Traps:** Runs `ai-evaluation` (`turing` `groundedness` + `is_factually_consistent` with automatic fallback to `local` when rate-limited/429), backticked-symbol checking (allowing matched rule names like `security_api.md`), and keyword-omission contradiction checking (`_OMISSION_CLAIM_RE`, catching false `"missing timeout"` claims when `timeout=10` exists).
   - **Diff-Proof Fact Checker:** Final conservative filter (`quarantined_fact_check`).
4. **Sandbox & HITL ([`veripr/sandbox.py`](veripr/sandbox.py), [`veripr/github_bridge.py`](veripr/github_bridge.py), [`veripr/memory.py`](veripr/memory.py)):**
   - Detached `git worktree` verification (`py_compile` / `pytest` / `tsc`), explicit human approval gate before `git apply` or GitHub PR commenting, and SQLite persistence (`~/.veripr/veripr.db`, or `VERIPR_DB_PATH`).

---

## 3. Telemetry, Future AGI TraceAI & TrajectDB Trajectory Layer

- **Dual Layering (NOT Replacing SQLite or TraceAI):**
  - **SQLite (`VeriPRMemoryStore`)** stores full `ReviewRun` payloads, `diff_files`, `checkpoints`, and repo dismissal memory.
  - **Future AGI `traceAI` ([`veripr/telemetry.py`](veripr/telemetry.py)):** Registers `fi_instrumentation` (`ProjectType.OBSERVE`) + `traceai_openai.OpenAIInstrumentor` + `InMemorySpanRecorder` + `_TrajectDBOTLPSpanExporter` (`OTLPSpanExporter` -> `/v1/traces` with fast health-check gate).
  - **TrajectDB Layer ([`veripr/trajectory.py`](veripr/trajectory.py)):** Wraps `trajectdb.TrajectClient` (installed via `future-agi/trajectdb.git#subdirectory=sdk/python` under `[project.optional-dependencies].trajectdb` since `trajectdb` is not on PyPI). Records full lifecycle spans (`veripr.run`, `rules.match`, `llm.agent_round`, `tool.*`, `eval.<finding>`, `sandbox.verify`, `human.<decision>`) + AI/HITL scores.
- **Honest TrajectDB v1.12.0 Nuances:**
  - Server binaries (`trajectdb-v1.12.0-windows-amd64.zip` locally in `~/.veripr/bin/trajectdb.exe`, or `trajectdb-v1.12.0-linux-amd64.tar.gz` on Render) support CoW branches (`/api/v1/branches`), `create_replay_plan`, ATQL (`SHOW TREE`, `SHOW TIMELINE`, `DIFF TRAJECTORIES`, `ANALYZE CACHE`), ClickHouse HTTP, OTLP `/v1/traces`, and SQL `/api/v1/query`. Note `/api/v1/branches/{id}/spans` returns `404` on released `v1.12.0` (`v1.12.1` router addition), so `record_run` safely probes branch-overlay ingest and links forked trajectories cleanly via `forked_from_trace`, `forked_from_step`, `conversation_id=<branch>`, and `DIFF TRAJECTORIES`.
- **Real Checkpointed Counterfactual Branching:**
  - `VeriPRAgent.branch_review(...)` and `run_counterfactual_demo(...)` genuinely re-run VeriPR from `from_step=0` (new rules/model) or mid-run (`from_step > 0` preserving `obs-xxxxxx` ledger prefix & valid message snapshot from checkpoint).
  - SQL endpoint validation (`validate_readonly_sql`) enforces read/diagnostic statements only (`SELECT`, `WITH`, `SHOW`, `EXPLAIN`, `DIFF`, `ANALYZE`, `HYBRID`, `CLUSTER`, `SEARCH`, `DESCRIBE`).

---

## 4. Dual-Port Local Architecture vs Single-Port Render Deployment

- **Local Development:**
  - **`:8787` (`veripr serve` -> [`veripr/server.py`](veripr/server.py)):** Main VeriPR Portal (`/`), Live Studio (`/studio` + `TrajectoryExplorer`), **and** embedded Observatory (`/observatory`, proxying `/api/v1/*` to `TRAJECTDB_URL`).
  - **`:4318` (`veripr trajectdb start` -> [`veripr/observatory_proxy.py`](veripr/observatory_proxy.py)):** Transparent gateway wrapping internal `trajectdb.exe` on `:4319` (`TRAJECTDB_ENGINE_URL`), replacing TrajectDB's default built-in HTML (`GET /`, `/ui`) with VeriPR's inverted Crimson-Magenta UI while forwarding OTLP `/v1/traces`, REST `/api/v1/*`, ClickHouse `/?query=`, and `/mcp`. Strips loopback `Origin`/`Referer` and enforces `Accept-Encoding: identity` cleanly on local forwards.
- **Render Cloud Deployment (`render.yaml`):**
  - Blueprint: [`render.yaml`](render.yaml) · Build: [`scripts/render_build.sh`](scripts/render_build.sh) · Start: [`scripts/render_start.sh`](scripts/render_start.sh)
  - Exposes everything on Render's single `$PORT`: `scripts/render_build.sh` installs `.[trajectdb]`, builds `frontend/` -> `veripr/web/`, and installs SHA256-verified `trajectdb-v1.12.0-linux-amd64.tar.gz` into `~/.veripr/bin/trajectdb`.
  - `scripts/render_start.sh` boots internal `trajectdb` on loopback `127.0.0.1:4318` then executes `uvicorn veripr.server:create_app --factory --host 0.0.0.0 --port $PORT`. Both `/studio` and `/observatory` + `/api/v1/*` work seamlessly under one HTTPS URL (`https://<service>.onrender.com`).
  - Host middleware (`_is_allowed_host` in [`veripr/server.py`](veripr/server.py)) automatically permits `RENDER_EXTERNAL_HOSTNAME` and `*.onrender.com` when `RENDER` env vars are set, without weakening local DNS-rebinding checks.

---

## 5. Required Environment Variables (Set in Local `.env` or Render Dashboard)

Never commit `.env` or real API keys. Set in Render Dashboard (`sync: false` secrets in `render.yaml`):
- `VERIPR_API_KEY`: Primary LLM API key (e.g., Google Gemini key)
- `VERIPR_BASE_URL`: `https://generativelanguage.googleapis.com/v1beta/openai/` (or any OpenAI-compatible URL)
- `VERIPR_MODEL`: `gemini-3.5-flash-lite`
- `VERIPR_FALLBACK_API_KEY` / `VERIPR_FALLBACK_BASE_URL` / `VERIPR_FALLBACK_MODEL`: Optional failover (e.g., OpenRouter)
- `FI_API_KEY` / `FI_SECRET_KEY` / `FI_PROJECT_NAME`: Future AGI TraceAI & Turing Evals
- `GITHUB_TOKEN`: Optional, for remote PR fetching/commenting (`gh` fallback locally)
- Optional Render Disk / Persistence: `VERIPR_DB_PATH=/var/data/veripr.db`, `TRAJECTDB_DATA_DIR=/var/data/trajectdb`

---

## 6. Key Commands for Next IDE / Agent

```bash
# Frontend check & production build (outputs directly to veripr/web/)
cd frontend && npm run typecheck && npm run build

# Full Python test suite (18 tests incl. live TrajectDB & proxy tests if binary installed)
.\.venv\Scripts\python.exe -m pytest tests -v    # Windows
pytest tests -v                                   # macOS / Linux

# Runtime & live verification
veripr doctor --probe
veripr trajectdb start && veripr trajectdb sync && veripr trajectdb demo
veripr serve --host 127.0.0.1 --port 8787
```

**Note on Ephemeral Render Free Tier Filesystem:** Render Free web services reset container local storage on redeploy/sleep (`~/.veripr/`). Attach a paid Render Disk (`/var/data`) + set `VERIPR_DB_PATH` & `TRAJECTDB_DATA_DIR` if long-term session persistence across restarts is needed in production.
