# Security Policy

## Supported Versions

Security fixes are backported to the latest minor release line:

| Version | Supported |
|---|---|
| `0.4.x` | Yes |
| `< 0.4.0` | No — please upgrade to the latest release |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Report vulnerabilities privately using [GitHub Security Advisories](https://github.com/Aryanxp1/veripr/security/advisories/new).

Include as much detail as possible:
- Affected component (`veripr/server.py`, `veripr/sandbox.py`, `veripr/approval_auth.py`, MCP server, VS Code extension, desktop app, or mobile companion)
- Version or commit SHA (`veripr doctor`)
- Steps to reproduce or a minimal proof of concept
- Expected fail-closed behavior vs observed behavior

### Response Timeline
- Initial acknowledgment: within **72 hours**
- Triage & severity assessment: within **7 days**
- Coordinated fix and advisory publication upon verification

## Core Security Boundaries

VeriPR enforces the following boundaries by default:
- **Docker-only sandbox (`veripr/sandbox.py`, `veripr/regression_runner.py`):** Candidate tests run inside `--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true --pids-limit=128 --memory=512m --cpus=1` against a secret-free staged copy (stripping `.git`, `.env`, `*.pem`, keys). Host execution and `git apply --unsafe-paths` are forbidden.
- **WebAuthn (`UV=1`) human presence (`veripr/approval_auth.py`):** Patch application requires a short-lived, single-use `vpra_...` token bound to `(owner_id, run_id, finding_id, exact patch_hash)`. API-key sessions, scripted CLI commands, device tokens alone, and MCP calls cannot self-approve patches.
- **Multi-tenant isolation (`veripr/security.py`, `veripr/memory.py`, `veripr/server.py`):** Owner-scoped runs, persistent SQLite session revocation (`revoked_sessions`), pairing lockout after 5 failed attempts, fail-closed WebSocket scope checks, and owner-scoped TrajectDB reads (`owns_trace()` via indexed `review_runs.trace_id`).
- **Release provenance & known signing limits:** Releases include `SHA256SUMS.txt` and `veripr-build-provenance.json` with GitHub OIDC SLSA attestations. Desktop installers (`.exe`, `.dmg`, `.deb`) are currently unsigned and the Android APK is debug-signed for sideloading.

For deployment hardening and SQLite persistence guidance, see [`docs/deployment-persistence.md`](docs/deployment-persistence.md) and [`docs/mobile-approval-security.md`](docs/mobile-approval-security.md).
