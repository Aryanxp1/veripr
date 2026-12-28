# VeriPR for VS Code & Cursor

Zero-hallucination code review inside your editor — backed by verbatim `[[obs-id]]` evidence, explicit Future AGI Turing check labels (`check: turing` / `check: local fallback` / `check: unverified`), and fail-closed `--network=none` Docker patch verification.

## Features
- **Sidebar Findings Tree (`veriprFindings`):** Verified findings grouped by file with inline `Inspect` and context actions (`Approve`, `Verify in Docker Sandbox`, `Apply Verified Fix`, `Reject / Dismiss`), plus a **Quarantined** folder showing blocked candidates and why they were filtered.
- **Stitch Dark-Theme Finding Inspector Webview (`veripr.inspectFinding`):** Opens a focused panel displaying the explicit check label, `[[obs-xxxxxx]]` citations, verbatim quoted code vs proposed patch diff, and fail-closed action buttons.
- **Inline Squigglies & Rich Markdown Hover:** Jump to the exact anchored line and hover to inspect severity, check label, citations, Docker verification status, and quick action links.
- **Quick Fix Lightbulb (`CodeActionProvider`):** Trigger Quick Fix (`Ctrl+.` / `Cmd+.`) on flagged lines to inspect, approve, verify in Docker, or apply a verified fix.
- **Inline CodeLens actions** let you verify a patch in Docker and open the selected finding in Studio. Confirm with a WebAuthn passkey and apply in that same tab. A new tab or expired authorization requires fresh confirmation. Use **VeriPR: Refresh Review** to update the editor without another model call.
- **Status Bar Trigger:** Click `$(shield) VeriPR` to review workspace changes without leaving your editor.

## Backend API Endpoints Used
- `POST /api/review` — run workspace/staged/auto review
- `POST /api/runs/{run_id}/findings/{finding_id}/decision` — record `approved` or `rejected` — dismiss a finding to dismiss a finding
- `POST /api/runs/{run_id}/findings/{finding_id}/verify-sandbox` — verify patch inside offline `--network=none` Docker
- GET /api/runs and GET /api/runs/{run_id} — locate the Studio review and refresh findings

## Settings
- `veripr.serverUrl` (default: `http://127.0.0.1:8787`)
- `veripr.apiToken` (optional Bearer token for authenticated servers)
- `veripr.defaultMode` (`auto` | `workspace` | `staged`)

## Commands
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

## Setup
1. Start your local VeriPR backend (`start.bat` on Windows, `./start.sh`, or `python start.py`).
2. Install this extension from `veripr-vscode-0.4.1.vsix` (VS Code / Cursor: `Extensions → ... → Install from VSIX...`).

## Development
```bash
npm ci
npm run compile
npm test
```

See the full integration guide: [`docs/integrations.md`](../docs/integrations.md).
