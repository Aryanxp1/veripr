# TrajectDB Trajectory Layer & Observatory

VeriPR keeps SQLite as its durable local session store and optionally layers **[TrajectDB](https://github.com/future-agi/trajectdb)** on top for OTLP trace ingestion, SQL/ATQL trajectory querying, and genuine step-level counterfactual branching.

VeriPR degrades gracefully when the TrajectDB binary is offline (`trajectdb_synced: false`); nothing in core PR review or SQLite persistence depends on it.

## What TrajectDB Records

- OpenTelemetry spans exported via OTLP HTTP (`/v1/traces`) for every `veripr.review`, LLM round, tool call, quote anchor resolution, Future AGI evaluation, fact-check, and sandbox run.
- Structured lifecycle metadata linking related events via `trace_id`, `run_id`, `parent_run_id`, `branch_name`, and `branch_from_step`.
- Human-in-the-loop (HITL) decisions (`approved`, `rejected`, `applied`) and Docker sandbox verification scores.

## Observatory UI (Inverted Crimson-Magenta Edition)

[`veripr/observatory_proxy.py`](../veripr/observatory_proxy.py) runs a transparent gateway in front of TrajectDB so both `/observatory` (under `veripr serve` on `:8787`) and standalone `http://127.0.0.1:4318/` share VeriPR's design system in an inverted crimson-magenta palette:

- **Animated Neural Matrix Banner:** Restored animated magenta header summarizing live TrajectDB telemetry status.
- **Left Sidebar Navigation:** Trace Inspector, SQL & ATQL Console, Branches & Merkle Diff, Search & Clusters, plus live status and one-click SQLite → TrajectDB sync.
- **Master-Detail Trace Inspector:** Auto-loads recent traces into a dropdown picker, toggles between a proportional-latency **Waterfall** and parent-child **Tree**, and inspects any selected span in a 4-tab right pane (`Span Details` with one-click **`Replay from Step N`**, `Prompt Cache` reuse bar, `Replay Plan`, and `Raw JSON`).
- **Line-Numbered SQL & ATQL Console (`Ctrl+Enter`):** Execute read-only queries (`SELECT`, `SHOW TREE`, `ANALYZE CACHE`, `DIFF TRAJECTORIES`) with **clickable column sorting** and **`Export CSV`**.
- **Structured Search & Clusters:** Renders readable hit cards with direct `Inspect Trace →` links alongside collapsible raw JSON.
- **MCP Integration:** Coding agents can run read-only SQL/ATQL queries via `veripr_trajectdb_query` and fork counterfactual runs via `veripr_branch_review` (see [`docs/integrations.md`](integrations.md)).
- **Append-Only KV-Cache Telemetry:** `VeriPRAgent` preserves the prompt prefix across rounds (never mutating earlier tool turns within budget) and exports `input_tokens`, `output_tokens`, `cached_tokens`, `prefix_preserved`, and serialized `input_text` on `LLM` spans so `ANALYZE CACHE` reflects real shared-prefix reuse.
- **Multi-Tenant Guard & Owner-Scoped Endpoints:** Global TrajectDB endpoints (`/api/trajectdb/sync`, `/api/trajectdb/query`, `/api/trajectdb/start`, and remaining `/api/v1/*` routes) stay strictly admin-only on public and multi-tenant deployments (`tests/test_trajectdb_multitenant.py`). Authenticated non-admin users (non-device auth) can safely inspect only their own runs via `GET /api/v1/traces/<32hex>/(tree|timeline)` (backed by indexed `review_runs.trace_id` `owns_trace()`, fail-closed on shared/cross-owner traces — `tests/test_trajectdb_owner_read.py`), `GET /api/trajectories/{run_id}/cache`, and trace-pinned `POST /api/trajectories/{run_id}/preset` (`owner_id` enforced on spans and queries; `404` on cross-owner access — `tests/test_multitenant_trajectory_analytics.py`).

![How VeriPR Uses TrajectDB — Capture, Query, Branch & Verify](assets/veripr-trajectdb-flow.jpg)

![VeriPR Trajectory Explorer and Counterfactual Branching](screenshots/studio-trajectory-explorer.png)

![TrajectDB Observatory UI](screenshots/trajectdb-observatory-4318.png)

## Installing the Official Binary

Download the release binary matching your OS from [`future-agi/trajectdb` releases](https://github.com/future-agi/trajectdb/releases) into `~/.veripr/bin/` (e.g., `trajectdb.exe` on Windows or `trajectdb` on Linux/macOS) or add it to `PATH`.

Optional Python SDK extra:

```bash
pip install -e ".[dev,trajectdb]"
```

## CLI Commands

```bash
# Start TrajectDB engine (:4319) + VeriPR Observatory gateway (:4318)
veripr trajectdb start

# Backfill existing SQLite runs into TrajectDB
veripr trajectdb sync

# Live counterfactual demo: default.md rules vs security_api.md rules
veripr trajectdb demo

# Run read-only SQL / ATQL queries
veripr trajectdb query "SELECT model, conversation_id AS branch, COUNT(*) AS spans FROM spans GROUP BY model, branch"
veripr trajectdb query "SHOW TREE"
veripr trajectdb query "ANALYZE CACHE"

# Branch and genuinely re-run VeriPR from any checkpoint step
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md
```

## Binary-Backed CI

[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) downloads the pinned SHA256-verified Linux `trajectdb` binary and runs `tests/test_trajectdb.py` with `VERIPR_REQUIRE_LIVE_TRAJECTDB=1`, verifying live OTLP ingestion, SQL/ATQL queries, HITL score writes, counterfactual branching, and Observatory proxy guards with zero skips.
