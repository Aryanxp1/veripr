# Contributing to VeriPR

Thank you for contributing to **VeriPR**! We welcome bug reports, documentation fixes, benchmark expansions, and feature PRs.

## Good Places to Start

Check our open issues for well-scoped work:
- [#1](https://github.com/Aryanxp1/veripr/issues/1) — Full owner-scoped TrajectDB isolation for arbitrary SQL queries
- [#2](https://github.com/Aryanxp1/veripr/issues/2) — Improve PR review recall and token efficiency without increasing false alarms
- [#3](https://github.com/Aryanxp1/veripr/issues/3) — Expand paired buggy-vs-fixed offline Docker regression coverage
- [#4](https://github.com/Aryanxp1/veripr/issues/4) — iOS EAS builds and code-signed desktop/mobile release distribution

## Local Development Setup

VeriPR runs a shared Python engine (`veripr/`) consumed by the Web Studio (`frontend/`), Tauri 2 desktop app (`desktop/`), Expo mobile companion (`mobile/`), VS Code/Cursor extension (`vscode-extension/`), MCP server, and GitHub Action (`action.yml`).

### Prerequisites
- **Python 3.11 or 3.12** and **Git**
- **Node.js 24+** (for `frontend/`, `vscode-extension/`, `mobile/`, `desktop/`)
- **Docker Desktop** (optional locally; required for live `--network=none` sandbox tests)
- **Rust / Cargo** (only for `desktop/` Tauri 2 changes)

### Install & Run

```bash
git clone https://github.com/Aryanxp1/veripr.git
cd veripr
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate
pip install -e ".[dev,trajectdb]"
cp .env.example .env
```

Launch Studio and auto-start local TrajectDB (when installed):

```bash
python start.py
# Or: veripr serve --open
```

## Non-Negotiable Security & Quality Invariants

Every pull request must preserve these guarantees:

1. **No AI/scripted approval bypass:** Patch application requires Docker verification (`sandbox_mode == "docker"`, `ran == True`, `ok == True`, `verification_status == "verified"`), `human_decision == "approved"`, single-target non-sensitive patch validation, and a single-use, short-lived WebAuthn (`UV=1`) `vpra_...` approval token. Never trust client headers or weaken MCP/CLI approval refusals.
2. **Docker-only secret-free sandbox:** Never execute candidate patch tests on the host and never pass `git apply --unsafe-paths`. Reject path traversal, absolute paths, and symlink escapes.
3. **Frontend bundle sync:** After any change under `frontend/`, rebuild the committed bundle (`cd frontend && npm run typecheck && npm run build`). CI fails if `veripr/web/` drifts from `frontend/src/`.
4. **Action SHA pinning:** All third-party GitHub Actions in `.github/workflows/` and `action.yml` must remain pinned to full 40-character commit SHAs.
5. **Honest benchmarks & labels:** Keep deterministic gate ablation (`veripr eval`) separate from real public PR recall (`benchmarks/public_pr_results.json`). Never tune against the locked 12 held-out PRs (`benchmarks/adjudications.json`).

## Running Checks Before Opening a PR

```bash
# Backend test suite
pytest tests -v -rs

# Optional live TrajectDB binary tests (after `veripr trajectdb start`)
VERIPR_REQUIRE_LIVE_TRAJECTDB=1 pytest tests/test_trajectdb.py tests/test_trajectdb_multitenant.py tests/test_trajectdb_owner_read.py -v

# Frontend typecheck & committed bundle build
cd frontend && npm run typecheck && npm run build

# VS Code / Cursor extension
cd vscode-extension && npm run compile && npm test

# Mobile companion
cd mobile && npm run typecheck && npm test
```

## Pull Request Process

1. Fork the repository and create a branch from `main`.
2. Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `perf:`, `chore:`, `test:`).
3. Keep changes focused and add regression tests for bug fixes or security changes.
4. Make sure all 7 required `VeriPR CI` checks pass.

## Code of Conduct

By participating in this project, you agree to abide by our [Code of Conduct](CODE_OF_CONDUCT.md).
