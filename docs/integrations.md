# VeriPR Integrations: GitHub Action, `pre-commit`, MCP Server & VS Code / Cursor

VeriPR exposes the same grounded, fail-closed PR review engine across three everyday developer surfaces — no duplicated logic and no separate browser tab required.

- [1. GitHub Action (`action.yml`) & `pre-commit` Hooks](#1-github-action-actionyml--pre-commit-hooks)
- [2. Zero-Dependency MCP Server (`veripr mcp`)](#2-zero-dependency-mcp-server-veripr-mcp)
- [3. VS Code & Cursor Extension (`vscode-extension/`)](#3-vs-code--cursor-extension-vscode-extension)

---

## 1. GitHub Action (`action.yml`) & `pre-commit` Hooks

### Drop-in Pull Request Workflow

Add `.github/workflows/veripr.yml` (see [`docs/examples/github-action-veripr-pr.yml`](examples/github-action-veripr-pr.yml)):

```yaml
name: VeriPR Grounded PR Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write
  security-events: write

jobs:
  veripr-review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - uses: Aryanxp1/veripr@v0.4.2 # ships action.yml and .pre-commit-hooks.yaml
        with:
          api-key: ${{ secrets.VERIPR_API_KEY }}
          fi-api-key: ${{ secrets.FI_API_KEY }}
          fi-secret-key: ${{ secrets.FI_SECRET_KEY }}
          fail-on: high
          upload-sarif: "true"
          post-pr-comment: "true"
```

### Action Inputs ([`action.yml`](../action.yml))

| Input | Required | Default | Description |
|---|---|---|---|
| `api-key` | **Yes** | — | LLM provider API key (Gemini, OpenRouter, Groq, or OpenAI). |
| `base-url` | No | `""` | Optional OpenAI-compatible base URL override. |
| `model` | No | `""` | Optional model override. |
| `fi-api-key` | No | `""` | Optional Future AGI API key for live `turing_flash` evals and TraceAI. |
| `fi-secret-key` | No | `""` | Optional Future AGI secret key for live `turing_flash` evals and TraceAI. |
| `mode` | No | `"auto"` | Review mode (`auto`, `range`, `commit`, or `scan`). |
| `base-ref` | No | `""` | Optional base git ref for `--mode range`. |
| `head-ref` | No | `""` | Optional head git ref for `--mode range`. |
| `fail-on` | No | `"high"` | Exit non-zero (`2`) when verified findings meet or exceed severity (`critical`, `high`, `medium`, `low`, or empty). |
| `sarif-file` | No | `"veripr.sarif"` | Output path for the SARIF 2.1.0 report. |
| `upload-sarif` | No | `"false"` | Upload generated SARIF report to GitHub Code Scanning via `github/codeql-action/upload-sarif@v3`. |
| `post-pr-comment` | No | `"false"` | Post verified findings as a PR comment (requires `pull-requests: write`). |
| `max-files` | No | `"12"` | Maximum files to inspect in `scan` mode. |
| `python-version` | No | `"3.12"` | Python version used to run VeriPR. |

### Action Outputs ([`action.yml`](../action.yml))

| Output | Description |
|---|---|
| `run-id` | VeriPR review run identifier (`run_id`). |
| `verified-count` | Count of verified findings grounded in `[[obs-xxxxxx]]` evidence. |
| `quarantined-count` | Count of blocked/quarantined hallucination candidates. |
| `sarif-path` | Path to the generated SARIF 2.1.0 report. |

### Key Runtime Behaviors

- **Automatic Full Multi-Commit PR Diff:** On `pull_request` events with `mode: auto` and no explicit `base-ref` / `head-ref`, the action automatically switches to `--mode range --base "$PR_BASE_SHA" --head "$PR_HEAD_SHA"` so every commit in the PR is reviewed (make sure `actions/checkout@v4` sets `fetch-depth: 0`).
- **GitHub Job Step Summary:** Runs with `--step-summary`, appending a Markdown summary table of verified findings, check labels (`turing` / `local fallback` / `unverified`), and quarantined candidates directly to `$GITHUB_STEP_SUMMARY`.
- **SARIF 2.1.0 Code Scanning Upload:** Always writes `sarif-file` and, when `upload-sarif: "true"`, uploads it via `github/codeql-action/upload-sarif@v3` (even when `fail-on` fails the job, via `if: always()`).
- **Automated PR Comments (`--ci-verified`):** When `post-pr-comment: "true"`, runs `veripr post-github "$RUN_ID" --pr "${REPO_SLUG}#${PR_REF_NUM}" --ci-verified`, allowing verified findings to be posted in CI before human approval.

### `pre-commit` Framework Hooks ([`.pre-commit-hooks.yaml`](../.pre-commit-hooks.yaml))

Add VeriPR to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/Aryanxp1/veripr
    rev: v0.4.2 # ships .pre-commit-hooks.yaml
    hooks:
      - id: veripr-staged # fails on verified high/critical findings
      # or stricter opt-in:
      # - id: veripr-staged-critical # fails only on verified critical findings
```

| Hook ID | Command | Fail Threshold |
|---|---|---|
| `veripr-staged` | `veripr review --repo . --mode staged --fail-on high` | `high` and `critical` |
| `veripr-staged-critical` | `veripr review --repo . --mode staged --fail-on critical` | `critical` only |

Both hooks run on `stages: [pre-commit]` with `pass_filenames: false` and `always_run: true`.

### Local Git Hook Installer (`veripr install-hook`)

Install a standalone `.git/hooks/pre-commit` hook without requiring the `pre-commit` framework:

```bash
# Install hook failing on high/critical verified findings
veripr install-hook --repo . --fail-on high

# Available flags:
#   --repo PATH                          Target git repository (default: .)
#   --fail-on {critical,high,medium,low} Minimum severity to block commit (default: high)
#   --uninstall                          Remove hook and restore backup if present
#   --json                               Emit JSON status output
```

- **Safe backup & chaining:** Any pre-existing `.git/hooks/pre-commit` is backed up to `pre-commit.veripr.bak` and chained using `HOOK_DIR="$(dirname "$0")"` so existing hooks keep working cleanly.
- **Cross-platform Python discovery:** Resolves `.venv` site-packages and the active Python interpreter automatically across Windows, macOS, and Linux.

---

## 2. Zero-Dependency MCP Server (`veripr mcp`)

[`veripr/mcp_server.py`](../veripr/mcp_server.py) implements a zero-dependency JSON-RPC 2.0 stdio Model Context Protocol (MCP) server exposing the real VeriPR engine to coding agents (Claude Code, Cursor, VS Code, Codex, and Antigravity).

### Transport & Stdout Frame Protection

- **Protocol Versions:** Supports `2025-03-26` and `2024-11-05` over stdio.
- **Stdout Frame Isolation:** On startup, `run_stdio_server()` redirects `sys.stdout` to `sys.stderr` while keeping a private `protocol_out` handle strictly for JSON-RPC response lines. Any stray library print or diagnostic message goes to `stderr` and can never corrupt MCP stdio framing.
- **Desktop Sidecar Support:** When packaged as the Tauri desktop sidecar (`veripr/sidecar_main.py`), invoke `veripr-backend mcp` to launch the exact same stdio server.

### Exposed Tools (8 Total) & Official MCP Annotations

| Tool | Purpose | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` | Key Inputs |
|---|---|:-:|:-:|:-:|:-:|---|
| `veripr_status` | Check active LLM model, Future AGI keys, Docker daemon availability, TrajectDB reachability/counts, and reviewed repo count. | `true` | `false` | `true` | `false` | *(none)* |
| `veripr_review_diff` | Run a grounded VeriPR review on a local git repo or GitHub PR; quarantines hallucinations. | `false` | `false` | `false` | `true` | `repo_path`, `mode`, `pr_ref`, `base_ref`, `head_ref`, `commit`, `model`, `max_files` |
| `veripr_get_evidence` | Retrieve immutable `[[obs-xxxxxx]]` tool observations captured during a run. | `true` | `false` | `true` | `false` | `run_id` *(req)*, `obs_id` |
| `veripr_verify_patch_docker` | Test a candidate patch inside a hardened, secret-free, `--network=none` Docker container (never runs on host; marks `unverified` if Docker is offline). | `false` | `false` | `true` | `false` | `run_id` *(req)*, `finding_id` *(req)*, `timeout_seconds` (`45`) |
| `veripr_decide_finding` | Record an automated agent triage recommendation (`approved` or `rejected`). **Cannot grant independent human approval** — `approved` returns `isError: true` (`requires_human_approval: true`) and leaves `human_decision` untouched; `rejected` records `agent_recommended_decision` only. | `false` | `false` | `true` | `false` | `run_id` *(req)*, `finding_id` *(req)*, `decision` *(req)*, `reason` |
| `veripr_apply_patch` | **Fail-closed** patch apply enforced server-side: hard-locks `allow_unverified_override=False` and `require_authorization=True`; requires verified finding, authenticated WebAuthn step-up human approval (`UV=1`, never MCP, CLI scripts, API-key sessions, or spoofed headers), a short-lived single-use `approval_token` bound to `(owner_id, run_id, finding_id, exact patch_hash)`, single-target validation, AND Docker `ran=true`, `ok=true`, `verification_status='verified'`. | `false` | **`true`** | `false` | `false` | `run_id` *(req)*, `finding_id` *(req)*, `approval_token` *(req)* |
| `veripr_trajectdb_query` | Run a strictly read-only SQL or ATQL query (`SELECT`, `SHOW TREE`, `ANALYZE CACHE`, `DIFF TRAJECTORIES`) against TrajectDB. | `true` | `false` | `true` | `false` | `sql` *(req)* |
| `veripr_branch_review` | Fork a past run at `from_step` and genuinely re-run with a different model, prompt, or team ruleset (`security_api.md`, `default.md`). | `false` | `false` | `false` | `true` | `run_id` *(req)*, `from_step` (`0`), `rule_preset`, `model`, `prompt_override`, `branch_name` |

### Resources & Resource Templates

| URI / Template | MIME Type | Description |
|---|---|---|
| `veripr://health` | `application/json` | Live LLM config, Future AGI keys, Docker sandbox daemon, and TrajectDB status. |
| `veripr://runs/recent` | `application/json` | Latest 20 grounded PR review sessions persisted in SQLite. |
| `veripr://runs/{run_id}` *(template)* | `application/json` | Verified findings, quarantined hallucinations, check labels, and observations for one run. |

### Prompts

| Prompt | Arguments | Workflow |
|---|---|---|
| `pre_pr_audit` | `repo_path` *(optional, `.`)*, `mode` *(optional, `staged`)* | Reviews local changes, inspects `[[obs-id]]` evidence and check labels, runs Docker verification, and asks for explicit approval before `veripr_decide_finding` or `veripr_apply_patch`. |
| `security_counterfactual` | `run_id` *(required)*, `rule_preset` *(optional, `security_api.md`)* | Branches an existing run from Step 0 with stricter security rules and summarizes newly caught findings and check-label deltas. |

### Client Setup (`veripr mcp config`)

Print ready-to-paste config snippets with your active Python interpreter and auto-detected `.venv` `PYTHONPATH`:

```bash
veripr mcp config --client claude        # Claude Code / Claude Desktop
veripr mcp config --client cursor        # Cursor
veripr mcp config --client vscode        # VS Code (stdio servers format)
veripr mcp config --client codex         # Codex CLI (mcp_servers format)
veripr mcp config --client antigravity   # Antigravity
veripr mcp config --client all           # Print all five configs at once
```

---

## 3. VS Code & Cursor Extension (`vscode-extension/`)

The [`vscode-extension/`](../vscode-extension/) package brings VeriPR directly into VS Code and Cursor (`^1.85.0`) backed by your local or authenticated VeriPR server.

### Features

- **Sidebar Findings Tree (`veriprFindings`):** Verified findings grouped by file plus a **Quarantined** folder explaining why candidates were withheld. Includes inline eye (`Inspect Finding Details`) and context actions (`Approve`, `Verify in Docker Sandbox`, `Apply Verified Fix`, `Reject / Dismiss`).
- **Stitch Dark-Theme Finding Inspector Webview Panel (`veripr.inspectFinding`):** Opens a dedicated dark-theme detail view displaying the explicit check label (`turing` / `local fallback` / `unverified`), clickable `[[obs-xxxxxx]]` citations, verbatim quoted code vs proposed patch diff, and fail-closed action buttons.
- **Inline Diagnostics & Squigglies:** Anchors verified findings to the exact line range in the editor.
- **Rich Markdown Hover Provider:** Hover any flagged line to see severity, check label, `[[obs-xxxxxx]]` citations, Docker verification status, and quick action command links.
- **Quick Fix Lightbulb (`CodeActionProvider`):** Trigger Quick Fix (`Ctrl+.` / `Cmd+.`) on a flagged line to jump straight to Approve, Verify in Docker, Inspect Details, or Apply Verified Fix.
- **Inline CodeLens actions** let you verify a patch in Docker and open the selected finding in Studio. Confirm with a WebAuthn passkey and apply in that same tab. A new tab or expired authorization requires fresh confirmation. Use **VeriPR: Refresh Review** to update the editor without another model call.
- **Status Bar Trigger:** Click `$(shield) VeriPR` in the bottom status bar to review workspace changes and see live verified/blocked counts.

### Backend API Endpoints Used

| Action | HTTP Request |
|---|---|
| Run Review | `POST /api/review` |
| Approve / Reject | `Approve` opens VeriPR Studio for WebAuthn (`UV=1`) step-up approval (API-key sessions cannot self-approve patches). `Reject` calls `POST /api/runs/{run_id}/findings/{finding_id}/decision`. |
| Verify in Offline Docker | `POST /api/runs/{run_id}/findings/{finding_id}/verify-sandbox` |
| Apply in Studio | Opens the selected finding in Studio. Approval tokens stay in the browser. |
| Refresh Review | GET /api/runs/{run_id} |

### Extension Settings

| Setting | Default | Description |
|---|---|---|
| `veripr.serverUrl` | `"http://127.0.0.1:8787"` | Local or remote VeriPR backend URL. |
| `veripr.apiToken` | `""` | Optional Bearer token for authenticated servers. |
| `veripr.defaultMode` | `"auto"` | Default diff scope (`auto`, `workspace`, or `staged`). |

### Command Palette Reference

- `VeriPR: Review Workspace Changes` (`veripr.reviewWorkspace`)
- `VeriPR: Review Staged Changes` (`veripr.reviewStaged`)
- `VeriPR: Inspect Finding Details` (`veripr.inspectFinding`)
- `VeriPR: Approve Finding` (`veripr.approveFinding`)
- `VeriPR: Reject / Dismiss Finding` (`veripr.rejectFinding`)
- `VeriPR: Verify Patch in Docker Sandbox` (`veripr.verifyFindingDocker`)
- `VeriPR: Apply Verified Fix in Studio` (`veripr.applyVerifiedFix`)
- VeriPR: Refresh Review (veripr.refreshReview)
- `VeriPR: Jump to Finding` (`veripr.openFinding`)
- `VeriPR: Open Web Studio` (`veripr.openStudio`)
- `VeriPR: Open TrajectDB Observatory` (`veripr.openObservatory`)
- `VeriPR: Clear Review Findings` (`veripr.clearDiagnostics`)

### Build, Test & Install `.vsix`

```bash
cd vscode-extension
npm ci
npm run compile
npm test

# Package locally into veripr-vscode-0.4.2.vsix (requires @vscode/vsce):
# npx @vscode/vsce package
# Then in VS Code / Cursor: Extensions -> ... -> "Install from VSIX..."
```

See also [`vscode-extension/README.md`](../vscode-extension/README.md).
