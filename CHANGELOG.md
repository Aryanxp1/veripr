# Changelog

All notable changes to **VeriPR** are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [0.4.2] - 2026-12-29

### Added
- Owner-scoped TrajectDB query isolation and repaired Studio / VS Code review handoff (`3323fb0`).
- Recorded sample review walkthrough inside Studio with explicit incomplete-check surfacing (`2e210c6`).
- Zero-friction local TrajectDB auto-start on `veripr serve` / `viewer` / `start.py` (`--no-trajectdb` to opt out) (`737af16`).
- O(1) indexed `review_runs.trace_id` column with automatic legacy-row backfill for `owns_trace()` (`952bd5e`).
- Merged contributor PR [#5](https://github.com/Aryanxp1/veripr/pull/5): non-admin owners can read their own trace `tree`/`timeline` via `GET /api/v1/traces/<32hex>/(tree|timeline)` (`3b3a1f9`).
- Open-source governance files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, GitHub YAML issue forms, PR template, and Dependabot configuration.

### Changed
- Streamlined Studio review navigation, kept primary review actions visible, simplified workspace chrome, and aligned sandbox evidence presentation (`380b85e`, `a798648`, `36638a8`).
- Clarified VS Code extension vs Studio decision boundaries (`211e589`).
- Aligned Studio web portal copy, built-in docs, README badges, comparison table, and `pyproject.toml` metadata with `v0.4.2` (`2c0edbd` and release prep).

### Fixed
- Preserved recent reviews list when a refresh fails, preserved review context and patch evidence readability across screen sizes, and kept Docker status and trace reloads accurate (`ed69b0a`, `df0afa3`, `7e41d63`).
- Guarded `turing_rejected` with `not eval_errored` so unavailable/402/500 evaluators stay fail-closed (`unverified`) without falsely reporting a factual contradiction (`737af16`).

## [0.4.1] - 2026-12-27

### Added
- WebAuthn `android-key` hardware attestation (`OID 1.3.6.1.4.1.11129.2.1.17`) and issuer-signed X.509 CRL revocation checking (`VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM`).
- Optional mobile native hardware keystore JS bridge and staged reference Kotlin/Swift sources (`mobile/modules/veripr-hardware-keystore/`).
- Expanded `veripr doctor` diagnostics (`version`, `docker`, `webauthn_attestation`, `storage`).

### Changed
- Synchronized documentation and release manifests across all packages for `v0.4.1`.

## [0.4.0] - 2026-12-27

### Added
- Append-only KV-cache prefix preservation (`_build_llm_messages_window`) with live `KV Cache Hit` and `Prefix Breaks` tiles in Studio.
- Multi-language dependency context and offline Docker runners for Python, JS/TS, Go, and Rust.
- Owner-scoped TrajectDB analytics endpoints (`GET /api/trajectories/{run_id}/cache`, `POST /api/trajectories/{run_id}/preset`).
- Cross-platform release CI for macOS ARM64 (`.dmg`), Linux (`.deb`), Windows (`.exe`), VS Code/Cursor (`.vsix`), and Android debug APK.
- Automated scheduled SQLite backups for persistent cloud deployments (`render.persistent.yaml`).
- WebAuthn `fido-u2f` and `apple` anonymous attestation verification.

## [0.3.1] - 2026-12-26

### Added
- Persistent SQLite session revocation (`revoked_sessions`) across restarts and per-pairing-code failed-attempt lockout.
- Windows DPAPI secret-store CI on `windows-latest`, Python 3.11/3.12 CI matrix, and full 40-hex commit SHA pinning across all GitHub Actions.

## [0.3.0] - 2026-12-26

### Added
- Strict WebAuthn (`UV=1`) step-up approval enforcement, removing caller-supplied `public_key_pem` enrollment fallbacks and plaintext desktop PEM signing keys.
- Removed `git apply --unsafe-paths` from `veripr/regression_runner.py` with strict patch-path and symlink-escape rejection.
- Linux Tauri 2 Rust compilation checks in CI.

## [0.2.0] - 2026-12-26

### Added
- Atomic reservation/commit approval lifecycle for cloud apply jobs and fail-closed WebSocket scope filtering.
- Ephemeral demo vs persistent Render blueprints (`render.yaml`, `render.persistent.yaml`).
- Multi-repetition 24-PR benchmark harness with explicit coverage and error accounting.

## [0.1.0] - 2026-12-23

### Added
- Initial release of VeriPR: 4-layer anti-hallucination PR review engine, Docker `--network=none` sandbox, Future AGI TraceAI & Evals integration, TrajectDB Observatory, Studio UI, GitHub Action, MCP server, VS Code/Cursor extension, Windows Tauri desktop app, and Expo mobile companion.
