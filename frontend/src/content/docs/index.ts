import type { SearchResult } from '../../hooks/useCommandSearch';

export type DocSlug =
  | 'quickstart'
  | 'installation'
  | 'configuration'
  | 'cli-reference'
  | 'architecture'
  | 'anti-hallucination'
  | 'future-agi'
  | 'trajectdb'
  | 'review-rules'
  | 'studio'
  | 'github-bridge'
  | 'security';

export interface DocEntry {
  slug: DocSlug;
  title: string;
  markdown: string;
}

export const DOCS: Record<DocSlug, DocEntry> = {
  quickstart: {
    slug: 'quickstart',
    title: 'QuickStart',
    markdown: `
VeriPR is a grounded PR review and safe-patch agent engineered to prevent and quarantine LLM hallucinations before findings reach your team.

## 1. Clone and Install

\`\`\`bash
git clone https://github.com/Aryanxp1/veripr.git
cd veripr
python -m venv .venv
# Windows PowerShell:
.\\.venv\\Scripts\\Activate.ps1
# macOS / Linux:
source .venv/bin/activate
pip install -e ".[dev,trajectdb]"
\`\`\`

## 2. Configure Credentials

Copy \`.env.example\` to \`.env\` and provide your OpenAI-compatible API key (Google Gemini, OpenRouter, Groq, OpenAI, or Ollama) alongside your Future AGI TraceAI & Evals credentials:

\`\`\`env
VERIPR_API_KEY=your_gemini_api_key
VERIPR_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
VERIPR_MODEL=gemini-3.5-flash-lite

FI_API_KEY=your_future_agi_api_key
FI_SECRET_KEY=your_future_agi_secret_key
FI_PROJECT_NAME=veripr-hackathon
TRAJECTDB_URL=http://127.0.0.1:4318
\`\`\`

## 3. Verify Environment & Start TrajectDB

\`\`\`bash
veripr doctor --probe
veripr trajectdb start
\`\`\`

## 4. Launch Studio (1-Click) or Run CLI Review

Double-click \`start.bat\` (Windows), run \`./start.sh\` (macOS/Linux), or run \`python start.py\` — VeriPR auto-wires \`.venv\`, auto-starts the local TrajectDB engine when installed (\`--no-trajectdb\` to opt out), and opens \`http://127.0.0.1:8787/studio\`.

Packaged \`v0.4.2\` desktop installers (\`.exe\`, \`.dmg\`, \`.deb\`) are also available on [GitHub Releases](https://github.com/Aryanxp1/veripr/releases/tag/v0.4.2).

\`\`\`bash
# Review local uncommitted workspace changes or a GitHub repo/PR
veripr review --repo /path/to/repo --mode auto

# Run live counterfactual demo ("What if strict security rules were used?")
veripr trajectdb demo

# Launch VeriPR Studio & Observatory (http://127.0.0.1:8787/studio & /observatory)
veripr serve --open
\`\`\`
`,
  },
  installation: {
    slug: 'installation',
    title: 'Installation',
    markdown: `
VeriPR requires Python 3.11+ (CI tests 3.11 and 3.12), Git on your \`PATH\`, and Docker Desktop for isolated \`--network=none\` patch verification.

## Editable Development Install

\`\`\`bash
pip install -e ".[dev,trajectdb]"
# Print ready-to-paste MCP config for Cursor, Claude Code, VS Code, Codex, or Antigravity
veripr mcp config --client cursor
\`\`\`

## Included Stack

| Component | Package | Role |
|---|---|---|
| Agent & Server | \`fastapi\`, \`uvicorn\`, \`openai\`, \`pydantic\` | HTTP API, Web Studio & tool-calling loop |
| Future AGI Observability | \`fi-instrumentation-otel\`, \`traceai-openai\` | End-to-end OpenTelemetry traces |
| Future AGI Evaluation | \`ai-evaluation\`, \`litellm\` | Faithfulness, groundedness & contradiction gates |
| Persistence | Built-in \`sqlite3\` | Run history & repo-scoped dismissal memory |

## Verify Tests and Benchmark

\`\`\`bash
veripr eval
pytest -v
\`\`\`
`,
  },
  configuration: {
    slug: 'configuration',
    title: 'Configuration & Providers',
    markdown: `
VeriPR works with any OpenAI-compatible model endpoint by setting standard environment variables.

## Supported Environment Variables

| Variable | Description | Default |
|---|---|---|
| \`VERIPR_API_KEY\` | API key for OpenAI, Gemini OpenAI compat, OpenRouter, Groq, or local endpoints | Falls back to \`OPENAI_API_KEY\` |
| \`VERIPR_BASE_URL\` | OpenAI-compatible base URL | \`https://api.openai.com/v1\` |
| \`VERIPR_MODEL\` | Model identifier passed to completions | \`gpt-4o-mini\` |
| \`FI_API_KEY\` | Future AGI Tracing & Evals key | Local heuristic + OTel fallback |
| \`FI_SECRET_KEY\` | Future AGI secret key | Local fallback |
| \`FI_PROJECT_NAME\` | Project namespace inside Future AGI Observe | \`veripr-hackathon\` |
| \`VERIPR_ALLOWED_HOSTS\` | Comma-separated Host header allowlist for \`veripr serve\` | \`127.0.0.1,localhost,testserver\` |

## Custom Team Rules

Store custom review policies in \`.veripr/rules.json\` and Markdown rule files under \`.veripr/rules/\`.
`,
  },
  'cli-reference': {
    slug: 'cli-reference',
    title: 'CLI Reference',
    markdown: `
Key subcommands exposed through the \`veripr\` CLI:

## Environment & Diagnostics

- \`veripr doctor --probe\` — inspects version, LLM credentials, Future AGI keys, Docker daemon, WebAuthn attestation roots/CRLs, storage mode, and TrajectDB health.
- \`veripr config set --preset gemini VERIPR_API_KEY=<key>\` — writes provider presets.

## Reviewing & Scanning

\`\`\`bash
veripr review --repo /path/to/repo --mode workspace
veripr review --repo /path/to/repo --mode staged
veripr review --repo /path/to/repo --mode range --base main --head HEAD
veripr review --repo /path/to/repo --mode commit --commit HEAD~1
veripr review --repo /path/to/repo --pr owner/repo#123
veripr scan --repo /path/to/repo
\`\`\`

Pass \`--json\` for structured \`ReviewRun\` output, or \`--sarif veripr.sarif --fail-on high\` for CI gating.

## Evaluation, Hooks & MCP

- \`veripr eval\` — runs the 24-candidate deterministic gate suite (\`12/12 TP, 0/12 FP\`).
- \`veripr install-hook --repo . --fail-on high\` — installs the local \`pre-commit\` hook.
- \`veripr mcp\` / \`veripr mcp config --client cursor\` — starts the stdio MCP server or prints agent configs.

## Sandboxed Patch Verification & WebAuthn-Gated Apply

\`\`\`bash
veripr verify-patch <run_id> <finding_id>
veripr apply-patch <run_id> <finding_id> --approval-token <vpra_...>
veripr auth issue-enrollment-token --owner local
\`\`\`

Scripted approvals (\`veripr decide --decision approved\` and \`veripr apply-patch --approve\`) are **refused with exit code \`2\`**. Applying a patch requires both passing Docker \`--network=none\` verification and a short-lived, single-use WebAuthn (\`UV=1\`) \`vpra_...\` approval token minted through a trusted UI ceremony.

## TrajectDB, Backups & Studio Server

\`\`\`bash
veripr trajectdb start | sync | demo | query "SHOW TREE" | branch <run_id> --from-step 0 --rule security_api.md
veripr --db <path> db backup --dest <backup.db> --keep 7
veripr --db <path> db restore --from <backup.db> [--verify-only]
veripr serve --host 127.0.0.1 --port 8787 --open   # add --no-trajectdb to skip engine auto-start
\`\`\`
`,
  },
  architecture: {
    slug: 'architecture',
    title: 'Hybrid Architecture',
    markdown: `
VeriPR separates **semantic risk reasoning** (handled by the LLM tool-calling agent) from **deterministic verification** (enforced strictly in Python after model output).

## End-to-End Stage Pipeline

1. **Diff Ingestion & Rule Routing (\`diff_parser.py\`, \`rules.py\`):** Parses unified diffs into exact old/new line hunks and selects team rules from \`.veripr/rules.json\` plus a security content sniffer.
2. **Observation-Ledger Tool Loop (\`agent.py\`, \`tools.py\`):** Every call to \`inspect_diff_hunks\`, \`read_repo_file\`, \`search_codebase\`, and \`inspect_python_symbols\` mints an immutable \`[[obs-xxxxxx]]\` provenance record.
3. **Deterministic Quote Anchoring (\`anchor.py\`):** Matches quoted \`existing_code\` snippets against new hunks, full file contents, old hunks, and unique cross-file locations.
4. **Future AGI TraceAI & Evals (\`telemetry.py\`, \`evaluation.py\`):** Measures \`faithfulness\`, \`groundedness\`, and \`contradiction_detection\`, paired with backticked-symbol checking.
5. **Conservative Fact-Checker & HITL Gate (\`github_bridge.py\`, \`memory.py\`):** Validates unified diffs with \`git apply --check\`, persists dismissals to SQLite memory, and blocks unapproved writes or GitHub comments.
`,
  },
  'anti-hallucination': {
    slug: 'anti-hallucination',
    title: '4-Layer Anti-Hallucination Gate',
    markdown: `
Standard AI PR bots routinely guess wrong line numbers, cite fabricated helper functions, or comment on nonexistent code paths. VeriPR traps every failure class in four sequential gates.

## Layer 1 — Observation Citation Verification (\`quarantined_citation\`)

Findings must cite real, succeeded \`[[obs-xxxxxx]]\` IDs from the current session's \`ObservationLedger\`. Any finding referencing an invented ID or a failed tool observation is quarantined.

## Layer 2 — Deterministic Quote Anchoring (\`quarantined_ungrounded\`)

The model quotes verbatim code instead of guessing line numbers. VeriPR anchors across:
- New-side diff hunks
- Full post-change file content
- Old-side deleted hunks
- Unique cross-file relocation (when a model attributes a snippet to the wrong path), triggering at most one focused re-location pass before hard quarantine.

## Layer 3 — Diff-Proof Fact-Checker (\`quarantined_fact_check\`)

Filters findings explicitly contradicted by added/removed diff evidence while explicitly safeguarding security, memory-safety, and concurrency advisories from over-aggressive suppression.

## Layer 4 — Future AGI Evals & Backticked-Symbol Check (\`quarantined_eval\`)

Combines Future AGI \`ai-evaluation\` faithfulness, groundedness, and contradiction scores with deterministic verification that every backticked code identifier (\`\\\`symbol\\\`\`) actually appears in observed repository context.
`,
  },
  'future-agi': {
    slug: 'future-agi',
    title: 'Future AGI TraceAI & Evals',
    markdown: `
VeriPR is natively instrumented end-to-end with **Future AGI** observability and evaluation SDKs.

## TraceAI OpenTelemetry Instrumentation

\`veripr/telemetry.py\` registers \`fi_instrumentation.register\` (\`ProjectType.OBSERVE\`) and activates \`OpenAIInstrumentor\`. Every stage emits linked OTel spans stored both for cloud ingestion and local Studio inspection:

- \`veripr.review\`
- \`rules.match\`
- \`llm.agent_round\`
- \`tool.inspect_diff_hunks\`, \`tool.read_repo_file\`, \`tool.search_codebase\`
- \`anchor.resolve\`
- \`eval.finding\`
- \`fact_check.execute\`

Short-lived CLI runs invoke \`force_flush()\` via \`atexit\` so batch spans never drop on exit.

## Evaluation Gating

When \`FI_API_KEY\` and \`FI_SECRET_KEY\` are present, Turing cloud evaluators (\`groundedness\`, \`is_factually_consistent\`) combine with local deterministic NLI and symbol grounding; without keys, VeriPR runs offline deterministic evaluation seamlessly.
`,
  },
  trajectdb: {
    slug: 'trajectdb',
    title: 'TrajectDB & Counterfactual Branching',
    markdown: `
VeriPR layers **TrajectDB** alongside SQLite and Future AGI TraceAI to record complete PR-review trajectories over OTLP (\`/v1/traces\`) and structured span/score ingestion.

## What Gets Captured

- Agent root runs (\`veripr.run\`), rule resolution (\`rules.match\`), LLM rounds (\`llm.agent_round\`), and tool executions (\`tool.*\`) linked to \`[[obs-xxxxxx]]\` observation IDs.
- Verification gate verdicts (\`eval.<finding_id>\`), worktree sandbox runs (\`sandbox.verify.*\`), and HITL approval/rejection reward signals (\`+1.0\` / \`-1.0\`).

## Live Counterfactual Branching

Instead of faking replay, VeriPR forks any review from Step \`0\` (new rule set or model) or a mid-trajectory checkpoint (preserving exact gathered observations and message history) and re-runs the agent + 4-layer verification pipeline live:

\`\`\`bash
veripr trajectdb start
veripr trajectdb sync
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md
veripr trajectdb demo
\`\`\`

Open the **Trajectory Explorer** tab inside any Studio session or browse the standalone crimson-magenta **TrajectDB Observatory** at \`/observatory\` (or \`http://127.0.0.1:4318/\`).
`,
  },
  'review-rules': {
    slug: 'review-rules',
    title: 'Team Review Rules',
    markdown: `
Define repository-specific coding, security, and architectural rules under \`.veripr/\`, or scaffold them in one command:

\`\`\`bash
veripr init --repo .
\`\`\`

## Rules Registry (\`.veripr/rules.json\`)

Map file path globs to Markdown rule prompts:

\`\`\`json
{
  "default_rule": "default.md",
  "path_rule_map": {
    "api/**/*.py": "security_api.md",
    "**/*.py": "python.md"
  }
}
\`\`\`

In addition to glob matching, \`TeamRuleEngine\` sniffs diff content for sensitive APIs (\`@app.post\`, \`jwt\`, \`authorization\`, \`execute(f"\`, \`sqlite3.connect\`) so \`security_api.md\` elevates automatically. Inspect live rules and learned human dismissals inside Live Studio via **Rules & Memory** (\`GET /api/rules\`, \`GET /api/memory/feedback\`).
`,
  },
  studio: {
    slug: 'studio',
    title: 'Web Studio & Session Viewer',
    markdown: `
The VeriPR Studio delivers the complete grounded review workflow inside your browser via \`veripr serve\`.

## Capabilities

- **Stitch Triage Queue Focus Workbench:** 3-column workspace with **Review Inbox**, prioritized **Verified Findings** (\`J\`/\`K\` stepping) + **Quarantined** blocked hallucinations, **View Full File Diff** toggle, collapsible **PR Walkthrough** card, and live SSE **Cancel** control for in-flight reviews.
- **Verification & KV-Cache Telemetry:** Inspect Coverage & Anti-Hallucination counts, Token & Eval stats (\`turing\` / \`local fallback\` / \`unverified\`), **\`KV Cache Hit\`** and **\`Prefix Breaks\`** tiles, **Verify in Docker Sandbox** (hardened \`--network=none\` secret-free container for Python, JS/TS, Go, and Rust), and **WebAuthn (\`UV=1\`)** step-up approval gating **Apply Patch**.
- **Analysis & Traces Tab:** Click any \`[[obs-xxxxxx]]\` citation chip to jump directly to the exact tool output in the Evidence Ledger and inspect every Future AGI OpenTelemetry span waterfall bar.
- **Trajectory Explorer & Observatory:** Run live SQL/ATQL queries and genuine counterfactual branches in Studio or at \`/observatory\`.
- **Interactive Red-Team Lab (\`/benchmark\`):** Test arbitrary code & candidate claims live against \`POST /api/gate/probe\` across all 4 verification layers.
- **Offline HTML & SARIF 2.1.0 Export:** Download standalone HTML (\`/api/runs/{run_id}/export\`) or GitHub Code Scanning SARIF 2.1.0 (\`/api/runs/{run_id}/export.sarif\`, verified findings only).
`,
  },
  'github-bridge': {
    slug: 'github-bridge',
    title: 'GitHub PR Bridge & CI SARIF Gate',
    markdown: `
Review remote GitHub pull requests directly using an authenticated \`gh\` CLI installation or a \`GITHUB_TOKEN\` environment variable (ideal for headless CI and Render deployments).

## Fetching, SARIF Export & CI Severity Gate

\`\`\`bash
veripr review --repo . --mode range --base origin/main --head HEAD --sarif veripr.sarif --fail-on high
veripr review --pr owner/repo#123
\`\`\`

- \`--sarif veripr.sarif\` emits OASIS **SARIF 2.1.0** containing **only verified findings** ready for \`github/codeql-action/upload-sarif@v3\`.
- \`--fail-on <critical|high|medium|low>\` returns exit code \`2\` strictly on verified findings at or above severity — quarantined hallucinations never break CI.
- See \`docs/examples/github-action-veripr-pr.yml\` for a drop-in GitHub Actions workflow.

## Approval-First PR Comment Gate

Posting comments back to GitHub (\`POST /api/runs/{run_id}/post-github\`) requires:
1. Findings must hold \`status === "verified"\`.
2. At least one finding must have explicit \`human_decision === "approved"\`.

Requests with zero approved findings return HTTP \`409 Conflict\` so unreviewed AI text never touches a live pull request.
`,
  },
  security: {
    slug: 'security',
    title: 'Host Guard & Safety Controls',
    markdown: `
VeriPR hardens local developer sessions and public cloud deployments (Render) by default across network, filesystem, git, SQL, and patch boundaries.

## Host Allowlist, CSRF & Security Headers

Both \`veripr/server.py\` and \`veripr/observatory_proxy.py\` enforce:
- DNS-rebinding \`Host\` allowlist (\`VERIPR_ALLOWED_HOSTS\`, plus \`.onrender.com\` when deployed on Render).
- Same-origin \`Origin\` checks blocking cross-site browser requests (\`403\`).
- \`X-Content-Type-Options: nosniff\`, \`X-Frame-Options: DENY\`, \`Referrer-Policy: no-referrer\`, \`Permissions-Policy\`, and strict \`Content-Security-Policy\`.
- Optional \`VERIPR_ACCESS_TOKEN\` Bearer / \`X-VeriPR-Token\` gate for public cloud deployments, plus automatic local-filesystem isolation on Render.

## WebAuthn Step-Up Approval, Revocation & Fail-Closed Sandbox

- **WebAuthn (\`UV=1\`) Human Presence:** No plaintext desktop PEM keys or \`os_dialog\` fallbacks. WebAuthn enrollment strictly verifies CBOR attestation (no caller-supplied \`public_key_pem\`) and requires an owner-controlled, one-time, expiring enrollment token (\`veripr auth issue-enrollment-token --owner <user>\`). Optional X.509 hardware attestation verifies \`packed\` \`x5c\`, \`fido-u2f\`, \`apple\`, and \`android-key\` chains with issuer-signed CRL revocation checking (\`VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM\`).
- **Persistent Session Revocation & Pairing Lockout:** Logged-out session cookie SHA-256 digests persist in SQLite (\`revoked_sessions\`) across restarts. Pairing codes lock out after \`5\` failed attempts.
- **Docker-Only Secret-Free Sandbox:** Runs tests strictly inside \`--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true\` with strict patch-path and symlink validation (never \`git apply --unsafe-paths\`).
- **Secret Blocking, Single-Target Patches & Owner-Scoped TrajectDB Reads:** \`is_sensitive_repo_path\` blocks \`.env\`, \`*.pem\`, \`*.key\`, SSH keys, and \`.git/*\`. \`validate_patch_targets\` enforces single-target non-sensitive patches. Non-admin authenticated users may read only their own trace \`tree\`/\`timeline\` (\`GET /api/v1/traces/<32hex>/(tree|timeline)\` via indexed \`owns_trace()\`, non-device auth, fail-closed on shared/cross-owner traces), \`GET /api/trajectories/{run_id}/cache\`, and trace-pinned \`POST /api/trajectories/{run_id}/preset\`. Both query routes accept trace-specific reads of spans and scores, tree and timeline views, cache analysis, and diffs between two exclusively owned traces. Global queries, engine controls, and sync remain admin-only.
`,
  },
};

export function searchDocs(query: string): SearchResult<DocSlug>[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const results: SearchResult<DocSlug>[] = [];
  for (const entry of Object.values(DOCS)) {
    const idx = entry.markdown.toLowerCase().indexOf(q);
    const titleHit = entry.title.toLowerCase().includes(q);
    if (titleHit || idx !== -1) {
      const snippet = idx !== -1
        ? entry.markdown.slice(Math.max(0, idx - 36), idx + 84).replace(/\s+/g, ' ').trim()
        : entry.markdown.replace(/\s+/g, ' ').slice(0, 100).trim();
      results.push({ slug: entry.slug, title: entry.title, snippet });
    }
  }
  return results;
}
