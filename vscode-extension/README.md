# VeriPR for VS Code & Cursor

Zero-hallucination code review inside your editor — backed by verbatim `[[obs-id]]` evidence, explicit Future AGI Turing check labels (`check: turing` / `check: local fallback` / `check: unverified`), and fail-closed `--network=none` Docker patch verification.

## Features
- **Sidebar Findings Tree:** Verified findings grouped by file plus a **Quarantined (Blocked Hallucinations)** folder showing blocked candidates and why they were filtered.
- **Inline Squigglies & CodeLens Actions:** Jump to the exact anchored line and run **`Approve`**, **`Verify in Docker`**, and **`Apply Fix`** (strictly locked until both Approved and Docker-verified).
- **Status Bar Trigger:** Click `$(shield) VeriPR` to review workspace changes without leaving your editor.

## Setup
1. Start your local VeriPR backend (`start.bat` on Windows, `./start.sh`, or `python start.py`).
2. Install this extension from `veripr-vscode-0.1.0.vsix` (VS Code / Cursor: `Extensions → ... → Install from VSIX...`).
3. Optional settings:
   - `veripr.serverUrl` (default: `http://127.0.0.1:8787`)
   - `veripr.apiToken` (optional Bearer token for authenticated servers)
   - `veripr.defaultMode` (`auto` | `workspace` | `staged`)

## Development
```bash
npm install
npm run compile
npm test
```
