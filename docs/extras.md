# Extras: Full CLI, Providers, Render Deployment & Screenshots

Additional operational references moved out of [`README.md`](../README.md) so the main README stays focused. Zero code was removed.

## Supported Model Providers & Automatic Failover

VeriPR uses any OpenAI-compatible chat/tool-calling endpoint with automatic cross-provider failover (`VERIPR_FALLBACK_*`).

<p>
<img src="../frontend/src/assets/providers/gemini.svg" alt="Gemini" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/openai.svg" alt="OpenAI" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/anthropic.svg" alt="Anthropic" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/deepseek.svg" alt="DeepSeek" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/mistral.svg" alt="Mistral" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/qwen.svg" alt="Qwen" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/xai.svg" alt="xAI" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/kimi.svg" alt="Kimi" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/minimax.svg" alt="MiniMax" width="22" /> &nbsp;
<img src="../frontend/src/assets/providers/zai.svg" alt="Z.ai" width="22" />
</p>

```bash
veripr config providers
veripr config set --preset gemini VERIPR_API_KEY=your_gemini_key FI_API_KEY=your_fi_key FI_SECRET_KEY=your_fi_secret
# Optional automatic failover provider:
veripr config set \
  VERIPR_FALLBACK_BASE_URL=https://openrouter.ai/api/v1 \
  VERIPR_FALLBACK_MODEL=nvidia/nemotron-3.5-lightning:free \
  VERIPR_FALLBACK_API_KEY=your_openrouter_key
```

## Full CLI Reference

```bash
# Connectivity & observability probe
veripr doctor --probe

# Scaffold custom .veripr/ team rules in any repository (additive & idempotent)
veripr init --repo .

# Reviews: local diffs, repository URLs, GitHub PRs, full scan + SARIF CI gate
veripr review --repo . --mode auto
veripr review --repo . --mode auto --step-summary    # Append Markdown summary to $GITHUB_STEP_SUMMARY
veripr review --repo https://github.com/Aryanxp1/catizen
veripr review --pr owner/repo#123
veripr scan --repo . --max-files 10 --sarif veripr.sarif --fail-on high

# Everyday developer integrations (Git hook & zero-dependency MCP server)
veripr install-hook --repo . --fail-on high           # Backup/chain .git/hooks/pre-commit (--uninstall supported)
veripr mcp                                            # Run stdio JSON-RPC MCP server (8 tools, resources, prompts)
veripr mcp config --client cursor                     # Print config for claude | cursor | vscode | codex | antigravity | all

# Sessions, SARIF/HTML export, GitHub PR comment, Docker sandbox patch test, HITL decision & apply
veripr sessions list
veripr sessions export <run_id> --format sarif --out veripr.sarif
veripr sessions export <run_id> --format html --out veripr-report.html
veripr post-github <run_id> --pr owner/repo#123 --ci-verified
veripr verify-patch <run_id> <finding_id>
veripr decide <run_id> <finding_id> --decision rejected   # approved is refused (exit 2); approve via trusted UI
veripr apply-patch <run_id> <finding_id> --approval-token <vpra_...>

# Benchmarks
veripr eval --require-turing                 # 24-candidate synthetic gate suite
veripr eval --e2e --save-report            # 6-PR synthetic end-to-end suite
veripr eval --public-prs --save-report     # 24 real merged public GitHub PRs vs plain baseline

# Web Portal & Live Studio (http://127.0.0.1:8787)
# Routes: /, /studio, /observatory, /benchmark, /docs, /blog, /api/docs
python start.py               # Zero-friction launcher (auto-wires .venv & opens browser)
veripr serve --open           # Direct CLI server launch with browser auto-open
```

## One-Click Render Deployment

[`render.yaml`](../render.yaml), [`scripts/render_build.sh`](../scripts/render_build.sh), and [`scripts/render_start.sh`](../scripts/render_start.sh) bundle VeriPR, the React portal, and the Linux TrajectDB binary behind Render's single public `$PORT`:

1. Render Dashboard → **New +** → **Blueprint** → select `Aryanxp1/veripr`.
2. Provide secret env vars (`VERIPR_API_KEY`, `FI_API_KEY`, `FI_SECRET_KEY`, and optionally `VERIPR_FALLBACK_API_KEY` / `GITHUB_TOKEN` / `VERIPR_ACCESS_TOKEN`).
3. On public Render deployments (`RENDER` / `RENDER_EXTERNAL_HOSTNAME` / `VERIPR_DISABLE_SANDBOX_EXEC=1`), patch execution is automatically **disabled** (HTTP `403`, `sandbox_mode: "disabled_public"`) so untrusted code never executes on the host.

## Portal & Studio Screenshots

### VeriPR Portal Hero (`http://127.0.0.1:8787/`)
![VeriPR Portal Home](screenshots/portal-hero.png)

### Live Studio Findings, Check Labels & Sandbox Verification
![VeriPR Live Studio Findings and Sandbox Verification](screenshots/studio-live-review.png)

### Evidence Ledger & Future AGI TraceAI Span Waterfall
![VeriPR Evidence Ledger and Trace Waterfall](screenshots/studio-trace-waterfall.png)

### Anti-Hallucination Benchmark & Red-Team Lab
![VeriPR Benchmark Ablation](screenshots/benchmark-live.png)

## Security Controls

- **Docker-only patch execution:** `veripr/sandbox.py` runs tests strictly inside `--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true --pids-limit=128 --memory=512m --cpus=1 --tmpfs /tmp:rw,nosuid,size=64m` against a secret-free staged copy (stripping `.git`, `.env`, `*.pem`, keys) with a stripped client env. If Docker is unavailable, execution never falls back to the host — the patch is marked `unverified`.
- **Single-target patch containment:** `validate_patch_targets` blocks patches escaping the target file.
- **Secret blocking & flag safety:** `.env` and key files are blocked from scanner and agent file-read tools; git commands guard against flag injection.
- **Read-only Observatory proxy:** Strict SQL/ATQL read-only validation, `/api/v1/*` allowlist, same-origin CSRF checks, and optional `VERIPR_ACCESS_TOKEN` gate.

## Project Structure

```text
veripr/
├── start.py / start.bat / start.sh  # Zero-friction cross-platform Studio launchers (auto-venv & auto-open)
├── action.yml                       # Composite GitHub Action (PR SHA range, SARIF, --step-summary, --ci-verified)
├── .pre-commit-hooks.yaml           # pre-commit framework hooks (veripr-staged & veripr-staged-critical)
├── veripr/
│   ├── agent.py                     # Grounded tool-calling agent, checkpoints & mid-step counterfactual branching
│   ├── anchor.py                    # Deterministic quote anchoring, cross-file relocation & git patch checks
│   ├── benchmark.py                 # Gate suite, 6-PR synthetic E2E suite & 24 real public PR benchmark
│   ├── cli.py                       # Full CLI (doctor, config, review, scan, install-hook, mcp, sessions, eval, trajectdb, serve)
│   ├── control_plane.py             # Cloud control plane: device pairing, job orchestration, WS hub & push notifications
│   ├── control_plane_models.py      # Shared Pydantic v2 schemas (1:1 parity with TypeScript shared-contracts)
│   ├── desktop_setup.py             # Dependency detector & first-run desktop setup wizard
│   ├── device_bridge.py             # Outbound-only WSS bridge for private local repos (allowlist & fail-closed apply)
│   ├── diff_parser.py               # Unified diff parser & source-prioritized repo scanner
│   ├── evaluation.py                # Future AGI turing + local fallback + explicit check_label + symbol/omission guards
│   ├── github_bridge.py             # Safe local/PR resolution, gh CLI integration & human-gated patch application
│   ├── mcp_server.py                # Zero-dependency stdio MCP server (8 tools, annotations, resources, prompts)
│   ├── memory.py                    # SQLite WAL session store (with writable fallback) & feedback memory
│   ├── models.py                    # Pydantic models (ReviewRun, Finding, EvalVerdict, SandboxVerificationResult)
│   ├── observatory_proxy.py         # Transparent TrajectDB gateway serving inverted VeriPR Observatory on :4318
│   ├── paths.py                     # Shared writable runtime/config directory resolution helpers
│   ├── remote_worker.py             # Isolated ephemeral tempdir worker for GitHub PR reviews
│   ├── reporting.py                 # Cross-session compare, SARIF 2.1.0, HTML export & GitHub Step Summary
│   ├── rules.py                     # Glob rule matcher + security content-sniffer (.veripr/rules.json)
│   ├── sandbox.py                   # Docker-only secret-free, network-isolated patch verification
│   ├── secret_store.py              # Windows DPAPI / Fernet encrypted secret storage
│   ├── security.py                  # Auth, signed cookies, owner_id scoping & sliding-window rate limits
│   ├── server.py                    # FastAPI REST/SSE/WS portal, multi-tenant TrajectDB guards & control-plane APIs
│   ├── sidecar_main.py              # Loopback-only (127.0.0.1) PyInstaller sidecar (plus observatory & mcp subcommands)
│   ├── telemetry.py                 # Future AGI traceAI + OpenTelemetry OTLP exporter
│   ├── trajectory.py                # TrajectDB OTLP/SQL/ATQL/CoW branching & counterfactual demo
│   └── web/                         # Pre-built React portal assets
├── frontend/                        # Vite + React 18 + TypeScript + Tailwind SPA (Studio + Observatory)
├── vscode-extension/                # VS Code & Cursor extension (Diagnostics, CodeLens, Stitch Inspector, Hover, Quick Fix)
├── desktop/                         # Tauri 2 Windows shell bundling React portal + PyInstaller sidecar
├── mobile/                          # Expo React Native companion app (Android-first, iOS-compatible)
├── packages/shared-contracts/       # TypeScript interfaces matching veripr/control_plane_models.py
├── benchmarks/                      # real_public_prs.json, adjudications.json, original_tests_results.json, archives
├── docs/                            # integrations.md, demo-script.md, trajectdb.md, hybrid-architecture.md, future-agi-trace-study.md, extras.md
│   └── assets/                      # veripr-logo.svg, veripr-architecture.svg, veripr-trajectdb-flow.jpg
├── scripts/                         # Desktop sidecar/icon builders, benchmark Docker scripts & Render hooks
├── tests/                           # Automated pytest suite (security, live Docker, live TrajectDB, control plane, launchers)
├── .github/workflows/               # ci.yml (full backend+Docker+TrajectDB+frontend) & release-desktop-mobile.yml
├── render.yaml                      # Render Blueprint
├── CONTEXT.md                       # Developer & IDE handoff guide
└── LICENSE                          # MIT License
```
