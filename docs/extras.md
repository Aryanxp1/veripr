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
veripr review --repo https://github.com/Aryanxp1/catizen
veripr review --pr owner/repo#123
veripr scan --repo . --max-files 10 --sarif veripr.sarif --fail-on high

# Sessions, SARIF/HTML export, Docker sandbox patch test, HITL decision & apply
veripr sessions list
veripr sessions export <run_id> --format sarif --out veripr.sarif
veripr sessions export <run_id> --format html --out veripr-report.html
veripr verify-patch <run_id> <finding_id>
veripr decide <run_id> <finding_id> --decision approved
veripr apply-patch <run_id> <finding_id>

# Benchmarks
veripr eval --require-turing                 # 24-candidate synthetic gate suite
veripr eval --e2e --save-report            # 6-PR synthetic end-to-end suite
veripr eval --public-prs --save-report     # 24 real merged public GitHub PRs vs plain baseline

# Web Portal & Live Studio (http://127.0.0.1:8787)
# Routes: /, /studio, /observatory, /benchmark, /docs, /blog, /api/docs
veripr serve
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
├── veripr/
│   ├── agent.py              # Grounded tool-calling agent, enum normalization, dedup & Gemini thought_signature
│   ├── anchor.py             # Deterministic quote anchoring, cross-file relocation & git patch checks
│   ├── benchmark.py          # Gate suite, 6-PR synthetic E2E suite & 24 real public PR benchmark
│   ├── cli.py                # Full CLI (doctor, config, review, scan, sessions, eval, trajectdb, serve)
│   ├── diff_parser.py        # Unified diff parser & source-prioritized repo scanner
│   ├── evaluation.py         # Future AGI turing + local fallback + explicit check_label + symbol/omission guards
│   ├── github_bridge.py      # Safe local/PR resolution, gh CLI integration & human patch application
│   ├── memory.py             # SQLite session store & dismissed false-positive feedback memory
│   ├── models.py             # Pydantic models (ReviewRun, Finding, EvalVerdict.check_label, SandboxVerificationResult)
│   ├── observatory_proxy.py  # Transparent TrajectDB gateway serving inverted VeriPR UI on :4318
│   ├── reporting.py          # Cross-session compare, SARIF 2.1.0 & self-contained HTML export
│   ├── rules.py              # Glob rule matcher + security content-sniffer (.veripr/rules.json)
│   ├── sandbox.py            # Docker-only secret-free, network-isolated patch verification
│   ├── server.py             # FastAPI REST/SSE portal + /api/benchmark/public-prs + /api/trajectdb
│   ├── telemetry.py          # Future AGI traceAI + OpenTelemetry OTLP exporter
│   ├── trajectory.py         # TrajectDB OTLP/SQL/ATQL/CoW branching & counterfactual demo
│   └── web/                  # Pre-built React portal assets
├── frontend/                 # Vite + React 18 + TypeScript + Tailwind SPA
├── benchmarks/               # real_public_prs.json (+ diffs, before/after results), e2e_pr_cases.json, pr_eval_dataset.json
├── docs/                     # future-agi-trace-study.md, trajectdb.md, extras.md, assets/, screenshots/, examples/
├── scripts/                  # Render build & startup automation scripts
├── tests/                    # Automated test suite (44 tests incl. live Docker & live TrajectDB binary)
├── .github/workflows/ci.yml  # GitHub Actions CI
├── render.yaml               # Render Blueprint
├── CONTEXT.md                # Developer & IDE handoff guide
└── LICENSE                   # MIT License
```
