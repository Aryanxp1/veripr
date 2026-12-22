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

## 4. Run Your First Grounded Review or Counterfactual Demo

\`\`\`bash
# Review local uncommitted workspace changes or a GitHub repo/PR
veripr review --repo /path/to/repo --mode auto

# Run live counterfactual demo ("What if strict security rules were used?")
veripr trajectdb demo

# Launch VeriPR Studio & Observatory (http://127.0.0.1:8787/studio & /observatory)
veripr serve
\`\`\`
`,
  },
  installation: {
    slug: 'installation',
    title: 'Installation',
    markdown: `
VeriPR requires Python 3.11+ and Git on your \`PATH\`.

## Editable Development Install

\`\`\`bash
pip install -e ".[dev]"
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
VeriPR exposes five primary subcommands through the \`veripr\` CLI.

## veripr doctor

Inspects Python version, LLM credentials, base URL, Future AGI keys, and OpenTelemetry registration status.

## veripr review

\`\`\`bash
veripr review --repo /path/to/repo --mode workspace
veripr review --repo /path/to/repo --mode staged
veripr review --repo /path/to/repo --mode range --base main --head HEAD
veripr review --repo /path/to/repo --mode commit --commit HEAD~1
veripr review --repo /path/to/repo --pr owner/repo#123
\`\`\`

Pass \`--json\` to print the full structured \`ReviewRun\` payload, or \`--min-faithfulness 0.50\` to tighten the evaluation threshold.

## veripr eval

Runs the built-in hallucination & faithfulness benchmark suite (\`benchmarks/pr_eval_dataset.json\`) and prints naive vs VeriPR leakage stats.

## veripr apply-patch

\`\`\`bash
veripr apply-patch <run_id> <finding_id> --approve
\`\`\`

Validates the patch via \`git apply --check\` and applies it strictly only after human approval.

## veripr serve

\`\`\`bash
veripr serve --host 127.0.0.1 --port 8787
\`\`\`

Starts the VeriPR Web Portal & Studio backend on localhost with Host-header DNS-rebinding defense.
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
Define repository-specific coding, security, and architectural rules under \`.veripr/\`.

## Rules Registry (\`.veripr/rules.json\`)

Map file path globs or regex patterns to Markdown rule prompts:

\`\`\`json
{
  "rules": [
    {
      "name": "security-python.md",
      "patterns": ["*.py"],
      "priority": 100
    },
    {
      "name": "default.md",
      "patterns": ["*"],
      "priority": 1
    }
  ]
}
\`\`\`

In addition to filename matching, \`TeamRuleEngine\` sniffs diff content for sensitive APIs (SQL interpolation, \`eval\`, \`subprocess\`, secrets, TLS disable flags) so security rules apply automatically even in unconventional modules.
`,
  },
  studio: {
    slug: 'studio',
    title: 'Web Studio & Session Viewer',
    markdown: `
The VeriPR Studio replicates the full OpenCodeReview Viewer workflow directly inside your browser via \`veripr serve\`.

## Capabilities

- **Repositories & Sessions:** Browse grouped repositories, search by path, and launch new local or GitHub PR reviews.
- **Review Tab:** Inspect Coverage & Anti-Hallucination counts, Token & Eval stats, Severity / Category / Gate filters (\`Verified\` vs \`Quarantined Hallucinations\`), local Fixed/Ignored marks, numbered Existing Code vs Suggested Change diffs, and HITL controls.
- **Analysis & Traces Tab:** Click any \`[[obs-xxxxxx]]\` citation chip to jump directly to the exact tool output in the Evidence Ledger and inspect every Future AGI OpenTelemetry span waterfall bar.
- **Compare Sessions:** Diff any two sessions on the same repository into \`New\`, \`Persisting\`, \`Resolved\`, and \`Not reviewed\` buckets.
- **Export Offline HTML:** Download any session via \`/api/runs/{run_id}/export\` as a standalone, self-contained HTML artifact.
`,
  },
  'github-bridge': {
    slug: 'github-bridge',
    title: 'GitHub PR Bridge',
    markdown: `
Review remote GitHub pull requests directly using an authenticated \`gh\` CLI installation.

## Fetching & Posting

\`\`\`bash
veripr review --repo /path/to/local/clone --pr owner/repo#123
\`\`\`

Or run straight from the Web Studio by entering \`owner/repo#123\` in the **New Review** drawer.

## Approval-First Gate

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
Localhost developer servers can be targeted by DNS-rebinding or unapproved file-write tricks if left unprotected. VeriPR hardens both boundaries by default.

## DNS-Rebinding Host Allowlist

\`veripr/server.py\` wraps all HTTP and static routes in \`host_and_security_headers\` middleware rejecting unexpected \`Host\` headers with HTTP \`403\` (default allowed: \`127.0.0.1,localhost,testserver\`).

## Strict Security Headers

Responses enforce:
- \`X-Content-Type-Options: nosniff\`
- \`X-Frame-Options: DENY\`
- \`Referrer-Policy: no-referrer\`
- \`Content-Security-Policy: default-src 'self'; ... frame-ancestors 'none'\`

## Path Containment & Patch Verification

All repository read/search tools restrict targets strictly inside the configured repository root (\`is_relative_to\`), and patch application requires both explicit human approval and a clean \`git apply --check\`.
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
