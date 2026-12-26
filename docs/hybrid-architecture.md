# VeriPR Hybrid Desktop, Cloud Control Plane & Mobile Architecture

VeriPR ships as a single unified product built around **one agent engine** (`veripr/agent.py`, `veripr/sandbox.py`, `veripr/github_bridge.py`). Neither the Windows desktop shell, the cloud control plane, nor the Expo mobile companion duplicates review or verification logic.

## 1. System Topology

```
┌──────────────────────────────────────────────┐
│  Windows Desktop (Tauri 2 + React Webview)   │
│  ┌────────────────────────────────────────┐  │
│  │  PyInstaller Sidecar (veripr-backend)  │  │
│  │  • Binds strictly to 127.0.0.1:<port>  │  │
│  │  • X-VeriPR-Token (ephemeral 32-byte)  │  │
│  │  • Git, SQLite WAL, Docker-only sandbox│  │
│  │  • Future AGI TraceAI + Turing evals   │  │
│  │  • Optional local TrajectDB (4318)     │  │
│  │  • Windows DPAPI EncryptedSecretStore  │  │
│  └──────────────────┬─────────────────────┘  │
└─────────────────────┼────────────────────────┘
                      │ Outbound-only WSS
                      │ Authorization: Bearer vprd_<id>.<secret>
                      ▼
┌──────────────────────────────────────────────┐
│     Cloud Control Plane (FastAPI Server)     │
│  • Pairing sessions (single-use 6-char code) │
│  • SHA-256 hashed device tokens + owner_id   │
│  • DeviceConnectionHub (WS dispatch/stream)  │
│  • Job orchestration (strict 5-type enum)    │
│  • Minimal synced runs + Expo notifications  │
│  • Optional isolated remote PR worker        │
│    (GitHub PR refs only — ephemeral tmpdir)  │
└─────────────────────┬────────────────────────┘
                      │ HTTPS + WSS (Bearer vprd_...)
                      ▼
┌──────────────────────────────────────────────┐
│  Mobile Companion (Expo RN — Android / iOS)  │
│  • expo-secure-store (Keystore / Keychain)   │
│  • Device pairing, Start Review (local/PR)   │
│  • Live job progress, findings & evidence    │
│  • Check labels: turing / fallback / unver.  │
│  • Approve / Reject / Verify / Gated Apply   │
│  • Expo Push Notifications (deep-link run)   │
└──────────────────────────────────────────────┘
```

## 2. Security Threat Model & Non-Negotiable Controls

| Threat | Control |
|---|---|
| Local backend exposed to LAN/Internet | `sidecar_main.py` refuses any host outside `127.0.0.1`/`localhost`/`::1`; binds ephemeral port `0` |
| Unauthorized local IPC callers | Tauri spawns sidecar with `VERIPR_DESKTOP_MODE=1` and a fresh 32-byte hex `VERIPR_DESKTOP_TOKEN` required on all private `/api/*` requests |
| Plaintext secrets on disk | Desktop stores secrets via Windows DPAPI (`crypt32.dll` `CryptProtectData`) on Windows and Fernet (`0600` keyfile) elsewhere; mobile uses `expo-secure-store` |
| Plaintext device tokens in DB | Cloud generates `vprd_<device_id>.<secret>`, returns it **once** at pairing completion, and stores only `sha256(token)` |
| Cross-user IDOR on cloud APIs | Every device, job, synced run, push token, and notification query is scoped strictly by `owner_id` |
| Arbitrary remote shell execution | No shell execution endpoint exists. `JobType` is strictly limited to `review_local`, `review_remote_pr`, `verify_sandbox`, `decision`, `apply_patch`. Unknown types or shell fields fail immediately |
| Unauthorized local repo reads | Local desktop `review_local` jobs validate `realpath(repo_path)` against the user's explicit `allowed_repos` allowlist |
| Remote worker reading server disk | `review_remote_pr` rejects any local filesystem path and accepts only GitHub PR refs inside an ephemeral `TemporaryDirectory` |
| Bypassing Docker or human approval | Remote `apply_patch` hard-codes `allow_unverified_override=False` and requires `human_decision == "approved"` plus Docker `ran=true`, `ok=true`, `verification_status="verified"` |
| Browser CSRF against desktop sidecar | `is_same_origin_request` delegates desktop origin checks to `is_desktop_ui_origin` ([`veripr/observatory_proxy.py`](../veripr/observatory_proxy.py)), enforcing exact `urlparse` scheme/hostname/port/path matching for Tauri (`tauri://localhost`, `http://tauri.localhost`) and loopback origins while rejecting prefix-spoofed domains — enabled **only** when `VERIPR_DESKTOP_MODE=1` |
| Leaking full source trees to cloud | `SyncedRunPayload` transmits only findings, check labels, scores, verbatim diff snippets, `[[obs-xxxxxx]]` excerpts, sandbox status, and human decisions |

## 3. Shared Contracts

Backend Pydantic v2 models in [`veripr/control_plane_models.py`](../veripr/control_plane_models.py) map 1:1 to TypeScript interfaces in [`packages/shared-contracts/src/index.ts`](../packages/shared-contracts/src/index.ts):

- **Devices & Pairing:** `DeviceScope`, `DeviceCapabilities`, `PairingStartRequest/Response`, `PairingCompleteRequest/Response`, `DeviceRecord`
- **Jobs:** `JobType`, `JobStatus`, `ExecutionTarget`, `JobCreateRequest`, `JobEvent`, `JobRecord`
- **Minimal Sync:** `SyncedFindingSummary`, `SyncedObservationSummary`, `SyncedRunPayload`
- **Notifications:** `PushTokenRegisterRequest`, `PushTokenRecord`, `NotificationRecord`
- **Desktop Setup:** `DependencyCheckItem`, `DesktopDependenciesReport`, `DesktopSetupRequest`, `DesktopPairRequest`, `AllowedReposUpdateRequest`
- **WebSocket Protocol:** `WsHelloFrame`, `WsHeartbeatFrame`, `WsJobDispatchFrame`, `WsJobProgressFrame`, `WsJobResultFrame`, `WsJobErrorFrame`, `WsJobCancelFrame`

## 4. Build & Run Instructions

### Web App (unchanged)
```bash
python start.py            # or double-click start.bat (Windows) / ./start.sh (macOS & Linux)
# or direct CLI: veripr serve --open
# or frontend dev: cd frontend && npm run dev
```

### Windows Desktop Sidecar & Tauri 2 Shell
When packaged as `veripr-backend`, [`veripr/sidecar_main.py`](../veripr/sidecar_main.py) also exposes the `observatory` and `mcp` subcommands (`veripr-backend observatory` and `veripr-backend mcp`).

```bash
python scripts/build_sidecar.py
cd desktop && npm install && npm run tauri:build
```

### Mobile Companion (Expo Android / iOS)
```bash
cd mobile
npm install
npm run typecheck
npm test
npx expo export --platform android
# EAS cloud APK/AAB/IPA builds: eas build --platform android --profile preview
```

### Release CI
`.github/workflows/release-desktop-mobile.yml` builds the Windows MSVC Tauri 2 + PyInstaller NSIS installer on `windows-latest`, builds and tests the Android debug APK + bundle on `ubuntu-latest`, packages the VS Code/Cursor `.vsix`, runs `verify-checksums` (`SHA256SUMS.txt` + archive verification) on every `workflow_dispatch` and `v*` tag, and on `v*` tags attaches `VeriPR_0.3.1_x64-setup.exe`, `veripr-mobile-0.3.1-android-debug.apk`, `veripr-vscode-0.3.1.vsix`, `veripr-mobile-android-bundle.zip`, `veripr-build-provenance.json`, and `SHA256SUMS.txt` to the GitHub Release.

## 5. Deployment Persistence & Single-Instance Scope
- **SQLite WAL + in-memory WebSocket hub:** The cloud control plane runs cleanly on a single `uvicorn` worker (`--workers 1`). Do **not** scale to multiple workers/replicas while `DeviceConnectionHub` is in-memory and storage is SQLite.
- **Render blueprints:** [`render.yaml`](../render.yaml) is **demo-only ephemeral** (Free tier `/tmp/veripr/veripr.db`, wiped on restart/redeploy). For durable storage, use [`render.persistent.yaml`](../render.persistent.yaml) (Starter, `numInstances: 1`, Persistent Disk at `/var/data/veripr`). Full backup/recovery runbook: [`docs/deployment-persistence.md`](deployment-persistence.md).
- **When to upgrade:** Migrate to Postgres (state) + Redis pub/sub (WS fan-out) only when multi-replica horizontal scaling or high concurrent tenant write throughput is required.

## 6. Honest Limitations
- **Windows desktop code signing:** Local/CI installers are unsigned unless signing certificates (`TAURI_SIGNING_PRIVATE_KEY` / EV cert) are supplied (Windows SmartScreen will prompt on first launch).
- **Android APK signing:** Release CI builds a debug-signed sideloadable `.apk` (`assembleDebug`) for testing/judges; Google Play distribution requires a production release keystore (`EAS Build` or CI secrets).
- **Mobile approval keys:** Currently use biometric-gated `expo-secure-store` (`WHEN_PASSCODE_SET_THIS_DEVICE_ONLY`) with JS-side Ed25519 signing — **not** non-exportable StrongBox or Secure Enclave hardware keys. See [`mobile-approval-security.md`](mobile-approval-security.md).
- **Push notifications:** Real Expo Push API dispatch (`https://exp.host/--/api/v2/push/send`) activates only when `VERIPR_ENABLE_EXPO_PUSH=1`; otherwise notifications persist in SQLite for in-app polling/WebSocket delivery without claiming push succeeded.
- **Remote PR worker sandboxing:** Public cloud deployments (`VERIPR_PUBLIC_DEPLOY=1`) keep host patch mutations and sandbox execution disabled (`403`) unless dedicated isolated worker infrastructure is provisioned.
- **macOS / Linux desktop builds:** Tauri 2 shell targets Windows (`x86_64-pc-windows-msvc`) in release CI; macOS/Linux bundles require platform runners.
