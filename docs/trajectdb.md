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
## Owner-scoped queries

In the VeriPR portal, open **Trace Inspector** and choose one of your recent runs. In **SQL & ATQL Console**, select a preset for that trace. Use Studio to branch from a review checkpoint.

Authenticated users with a non-device session or API key can submit `{"sql": "..."}` to `POST /api/trajectdb/query` or `{"query": "..."}` to `POST /api/v1/query`. Replace the example IDs with your own 32-digit hexadecimal trace IDs.

```sql
SELECT step_index, name, status FROM spans WHERE trace_id = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ORDER BY step_index LIMIT 50
SELECT COUNT(*) FROM scores WHERE trace_id = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
DIFF TRAJECTORIES 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' VS 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
```

Send one statement per request. The server rebuilds supported queries from an allowlist and checks every trace against the indexed SQLite ownership records. Unknown, shared and other users' traces return HTTP 403. Looking up another user's run by run ID returns 404.

- A single `spans` or `scores` table supports selected columns, `*` or `COUNT(*)`, an exact trace ID, optional single-column ordering and a limit of up to 9999. Studio's trace presets also work.
- `SHOW TREE`, `SHOW TIMELINE` and `ANALYZE CACHE` take one trace ID. Both sides of a diff must belong exclusively to the caller.
- Global SQL, joins, subqueries, engine statistics, branch listings, sync and startup remain admin-only. Keep the standalone gateway and engine private. Tenant authorization runs in the VeriPR API.

Review spans carry `owner_id` in their attributes. The score SDK has no custom attributes, so VeriPR records the owner in `dataset_item_id` and retains the branch in `experiment_id`. SQLite is the authority for access decisions, including older records.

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
