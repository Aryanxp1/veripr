import{u as O,j as e,N as H,F}from"./index-C6SLJX7o.js";import{f as G,h as D,b as l,L as V}from"./react-D-0ZoiCv.js";import{u as q,e as B,a as M,S as N,M as W,d as Y}from"./docs-markdown-B0d8lavf.js";import{s as K}from"./icon-search-BOR7nAmq.js";const x={quickstart:{slug:"quickstart",title:"QuickStart",markdown:`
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
`},installation:{slug:"installation",title:"Installation",markdown:'\nVeriPR requires Python 3.11+ and Git on your `PATH`.\n\n## Editable Development Install\n\n```bash\npip install -e ".[dev]"\n```\n\n## Included Stack\n\n| Component | Package | Role |\n|---|---|---|\n| Agent & Server | `fastapi`, `uvicorn`, `openai`, `pydantic` | HTTP API, Web Studio & tool-calling loop |\n| Future AGI Observability | `fi-instrumentation-otel`, `traceai-openai` | End-to-end OpenTelemetry traces |\n| Future AGI Evaluation | `ai-evaluation`, `litellm` | Faithfulness, groundedness & contradiction gates |\n| Persistence | Built-in `sqlite3` | Run history & repo-scoped dismissal memory |\n\n## Verify Tests and Benchmark\n\n```bash\nveripr eval\npytest -v\n```\n'},configuration:{slug:"configuration",title:"Configuration & Providers",markdown:"\nVeriPR works with any OpenAI-compatible model endpoint by setting standard environment variables.\n\n## Supported Environment Variables\n\n| Variable | Description | Default |\n|---|---|---|\n| `VERIPR_API_KEY` | API key for OpenAI, Gemini OpenAI compat, OpenRouter, Groq, or local endpoints | Falls back to `OPENAI_API_KEY` |\n| `VERIPR_BASE_URL` | OpenAI-compatible base URL | `https://api.openai.com/v1` |\n| `VERIPR_MODEL` | Model identifier passed to completions | `gpt-4o-mini` |\n| `FI_API_KEY` | Future AGI Tracing & Evals key | Local heuristic + OTel fallback |\n| `FI_SECRET_KEY` | Future AGI secret key | Local fallback |\n| `FI_PROJECT_NAME` | Project namespace inside Future AGI Observe | `veripr-hackathon` |\n| `VERIPR_ALLOWED_HOSTS` | Comma-separated Host header allowlist for `veripr serve` | `127.0.0.1,localhost,testserver` |\n\n## Custom Team Rules\n\nStore custom review policies in `.veripr/rules.json` and Markdown rule files under `.veripr/rules/`.\n"},"cli-reference":{slug:"cli-reference",title:"CLI Reference",markdown:`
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
`},architecture:{slug:"architecture",title:"Hybrid Architecture",markdown:"\nVeriPR separates **semantic risk reasoning** (handled by the LLM tool-calling agent) from **deterministic verification** (enforced strictly in Python after model output).\n\n## End-to-End Stage Pipeline\n\n1. **Diff Ingestion & Rule Routing (`diff_parser.py`, `rules.py`):** Parses unified diffs into exact old/new line hunks and selects team rules from `.veripr/rules.json` plus a security content sniffer.\n2. **Observation-Ledger Tool Loop (`agent.py`, `tools.py`):** Every call to `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, and `inspect_python_symbols` mints an immutable `[[obs-xxxxxx]]` provenance record.\n3. **Deterministic Quote Anchoring (`anchor.py`):** Matches quoted `existing_code` snippets against new hunks, full file contents, old hunks, and unique cross-file locations.\n4. **Future AGI TraceAI & Evals (`telemetry.py`, `evaluation.py`):** Measures `faithfulness`, `groundedness`, and `contradiction_detection`, paired with backticked-symbol checking.\n5. **Conservative Fact-Checker & HITL Gate (`github_bridge.py`, `memory.py`):** Validates unified diffs with `git apply --check`, persists dismissals to SQLite memory, and blocks unapproved writes or GitHub comments.\n"},"anti-hallucination":{slug:"anti-hallucination",title:"4-Layer Anti-Hallucination Gate",markdown:`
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
`},"future-agi":{slug:"future-agi",title:"Future AGI TraceAI & Evals",markdown:"\nVeriPR is natively instrumented end-to-end with **Future AGI** observability and evaluation SDKs.\n\n## TraceAI OpenTelemetry Instrumentation\n\n`veripr/telemetry.py` registers `fi_instrumentation.register` (`ProjectType.OBSERVE`) and activates `OpenAIInstrumentor`. Every stage emits linked OTel spans stored both for cloud ingestion and local Studio inspection:\n\n- `veripr.review`\n- `rules.match`\n- `llm.agent_round`\n- `tool.inspect_diff_hunks`, `tool.read_repo_file`, `tool.search_codebase`\n- `anchor.resolve`\n- `eval.finding`\n- `fact_check.execute`\n\nShort-lived CLI runs invoke `force_flush()` via `atexit` so batch spans never drop on exit.\n\n## Evaluation Gating\n\nWhen `FI_API_KEY` and `FI_SECRET_KEY` are present, Turing cloud evaluators (`groundedness`, `is_factually_consistent`) combine with local deterministic NLI and symbol grounding; without keys, VeriPR runs offline deterministic evaluation seamlessly.\n"},trajectdb:{slug:"trajectdb",title:"TrajectDB & Counterfactual Branching",markdown:"\nVeriPR layers **TrajectDB** alongside SQLite and Future AGI TraceAI to record complete PR-review trajectories over OTLP (`/v1/traces`) and structured span/score ingestion.\n\n## What Gets Captured\n\n- Agent root runs (`veripr.run`), rule resolution (`rules.match`), LLM rounds (`llm.agent_round`), and tool executions (`tool.*`) linked to `[[obs-xxxxxx]]` observation IDs.\n- Verification gate verdicts (`eval.<finding_id>`), worktree sandbox runs (`sandbox.verify.*`), and HITL approval/rejection reward signals (`+1.0` / `-1.0`).\n\n## Live Counterfactual Branching\n\nInstead of faking replay, VeriPR forks any review from Step `0` (new rule set or model) or a mid-trajectory checkpoint (preserving exact gathered observations and message history) and re-runs the agent + 4-layer verification pipeline live:\n\n```bash\nveripr trajectdb start\nveripr trajectdb sync\nveripr trajectdb branch <run_id> --from-step 0 --rule security_api.md\nveripr trajectdb demo\n```\n\nOpen the **Trajectory Explorer** tab inside any Studio session or browse the standalone crimson-magenta **TrajectDB Observatory** at `/observatory` (or `http://127.0.0.1:4318/`).\n"},"review-rules":{slug:"review-rules",title:"Team Review Rules",markdown:'\nDefine repository-specific coding, security, and architectural rules under `.veripr/`, or scaffold them in one command:\n\n```bash\nveripr init --repo .\n```\n\n## Rules Registry (`.veripr/rules.json`)\n\nMap file path globs to Markdown rule prompts:\n\n```json\n{\n  "default_rule": "default.md",\n  "path_rule_map": {\n    "api/**/*.py": "security_api.md",\n    "**/*.py": "python.md"\n  }\n}\n```\n\nIn addition to glob matching, `TeamRuleEngine` sniffs diff content for sensitive APIs (`@app.post`, `jwt`, `authorization`, `execute(f"`, `sqlite3.connect`) so `security_api.md` elevates automatically. Inspect live rules and learned human dismissals inside Live Studio via **Rules & Memory** (`GET /api/rules`, `GET /api/memory/feedback`).\n'},studio:{slug:"studio",title:"Web Studio & Session Viewer",markdown:"\nThe VeriPR Studio delivers the complete grounded review workflow inside your browser via `veripr serve`.\n\n## Capabilities\n\n- **Repositories & Sessions:** Browse grouped repositories, inspect **Rules & Memory**, run the **1-Click Vulnerable PR Demo**, or review any local path or GitHub repo/PR URL.\n- **Review Tab:** Inspect Coverage & Anti-Hallucination counts, Token & Eval stats, Severity / Category / Gate filters (`Verified` vs `Quarantined Hallucinations`), LCS **Line Diff**, **Verify in Sandbox** (detached `git worktree` + `py_compile` / `pytest`), and HITL approval controls.\n- **Analysis & Traces Tab:** Click any `[[obs-xxxxxx]]` citation chip to jump directly to the exact tool output in the Evidence Ledger and inspect every Future AGI OpenTelemetry span waterfall bar.\n- **Trajectory Explorer & Observatory:** Run live SQL/ATQL queries and genuine counterfactual branches in Studio or at `/observatory`.\n- **Interactive Red-Team Lab (`/benchmark`):** Test arbitrary code & candidate claims live against `POST /api/gate/probe` across all 4 verification layers.\n- **Offline HTML & SARIF 2.1.0 Export:** Download standalone HTML (`/api/runs/{run_id}/export`) or GitHub Code Scanning SARIF 2.1.0 (`/api/runs/{run_id}/export.sarif`, verified findings only).\n"},"github-bridge":{slug:"github-bridge",title:"GitHub PR Bridge & CI SARIF Gate",markdown:'\nReview remote GitHub pull requests directly using an authenticated `gh` CLI installation or a `GITHUB_TOKEN` environment variable (ideal for headless CI and Render deployments).\n\n## Fetching, SARIF Export & CI Severity Gate\n\n```bash\nveripr review --repo . --mode range --base origin/main --head HEAD --sarif veripr.sarif --fail-on high\nveripr review --pr owner/repo#123\n```\n\n- `--sarif veripr.sarif` emits OASIS **SARIF 2.1.0** containing **only verified findings** ready for `github/codeql-action/upload-sarif@v3`.\n- `--fail-on <critical|high|medium|low>` returns exit code `2` strictly on verified findings at or above severity — quarantined hallucinations never break CI.\n- See `docs/examples/github-action-veripr-pr.yml` for a drop-in GitHub Actions workflow.\n\n## Approval-First PR Comment Gate\n\nPosting comments back to GitHub (`POST /api/runs/{run_id}/post-github`) requires:\n1. Findings must hold `status === "verified"`.\n2. At least one finding must have explicit `human_decision === "approved"`.\n\nRequests with zero approved findings return HTTP `409 Conflict` so unreviewed AI text never touches a live pull request.\n'},security:{slug:"security",title:"Host Guard & Safety Controls",markdown:"\nVeriPR hardens local developer sessions and public cloud deployments (Render) by default across network, filesystem, git, SQL, and patch boundaries.\n\n## Host Allowlist, CSRF & Security Headers\n\nBoth `veripr/server.py` and `veripr/observatory_proxy.py` enforce:\n- DNS-rebinding `Host` allowlist (`VERIPR_ALLOWED_HOSTS`, plus `.onrender.com` when deployed on Render).\n- Same-origin `Origin` checks blocking cross-site browser requests (`403`).\n- `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, and strict `Content-Security-Policy`.\n- Optional `VERIPR_ACCESS_TOKEN` Bearer / `X-VeriPR-Token` gate for public cloud deployments, plus automatic local-filesystem isolation on Render.\n\n## Secret Blocking, Single-Target Patches & Read-Only SQL\n\n- `is_sensitive_repo_path` blocks `.env`, `.env.*`, `*.pem`, `*.key`, SSH keys, and `.git/*` from repository scans and LLM tools.\n- `validate_patch_targets` ensures every sandboxed or applied patch touches exactly one non-sensitive file matching the finding target.\n- `/api/v1/*` Observatory proxy restricts endpoints to a strict allowlist and validates `POST /api/v1/query` through `validate_readonly_sql` (blocking SQL comments and mutating/export verbs).\n"}};function z(o){const c=o.trim().toLowerCase();if(!c)return[];const s=[];for(const n of Object.values(x)){const a=n.markdown.toLowerCase().indexOf(c);if(n.title.toLowerCase().includes(c)||a!==-1){const f=a!==-1?n.markdown.slice(Math.max(0,a-36),a+84).replace(/\s+/g," ").trim():n.markdown.replace(/\s+/g," ").slice(0,100).trim();s.push({slug:n.slug,title:n.title,snippet:f})}}return s}const _=[{groupLabel:"GETTING STARTED",items:[{label:"QuickStart",slug:"quickstart"},{label:"Installation",slug:"installation"},{label:"Configuration & Providers",slug:"configuration"}]},{groupLabel:"CORE ARCHITECTURE",items:[{label:"Hybrid Architecture",slug:"architecture"},{label:"4-Layer Anti-Hallucination Gate",slug:"anti-hallucination"},{label:"Future AGI TraceAI & Evals",slug:"future-agi"},{label:"TrajectDB & Counterfactuals",slug:"trajectdb"},{label:"CLI Reference",slug:"cli-reference"}]},{groupLabel:"INTEGRATIONS & SAFETY",items:[{label:"Team Review Rules",slug:"review-rules"},{label:"Web Studio & Session Viewer",slug:"studio"},{label:"GitHub PR Bridge",slug:"github-bridge"},{label:"Host Guard & HITL Safety",slug:"security"}]}],h=_.flatMap(o=>o.items),$=()=>{const{slug:o}=G(),c=D(),{isMobile:s}=O(),n=o&&o in x?o:"quickstart",a=x[n],[w,f]=l.useState(""),[T,k]=l.useState(""),{searchOpen:E,setSearchOpen:v,searchQuery:I,setSearchQuery:A,searchSelectedIdx:R,setSearchSelectedIdx:P,searchInputRef:C,searchResults:m}=q(z),u=l.useMemo(()=>B(a.markdown),[a.markdown]);l.useEffect(()=>{if(!u.length)return;const t=new IntersectionObserver(i=>{for(const r of i)r.isIntersecting&&f(r.target.id)},{rootMargin:"-80px 0px -60% 0px",threshold:0});return u.map(i=>document.getElementById(i.id)).filter(Boolean).forEach(i=>t.observe(i)),()=>t.disconnect()},[u]);const p=h.findIndex(t=>t.slug===n),y=p>0?h[p-1]:null,b=p>=0&&p<h.length-1?h[p+1]:null,g=l.useCallback(t=>{c(`/docs/${t}`),window.scrollTo(0,0)},[c]),S=l.useCallback(t=>{g(t),v(!1)},[g,v]),j=M(m,R,P,S),L=l.useCallback(t=>{const i=document.getElementById(t);if(i){const r=i.getBoundingClientRect().top+window.scrollY-90;window.scrollTo({top:r,behavior:"smooth"})}},[]);return e.jsxs("div",{style:{minHeight:"100vh",background:"#000000",paddingTop:72},children:[e.jsx(H,{}),e.jsxs("div",{style:{display:"flex",justifyContent:"flex-start",alignItems:"flex-start",maxWidth:1440,margin:"0 auto",minHeight:"calc(100vh - 72px)"},children:[!s&&e.jsxs("nav",{style:{position:"sticky",top:72,width:268,flexShrink:0,height:"calc(100vh - 72px)",overflowY:"auto",padding:"40px 12px 40px 24px"},children:[e.jsx(N,{placeholder:"Search docs…",onClick:()=>v(!0),style:{width:"100%",marginBottom:20}}),_.map((t,i)=>e.jsxs("div",{style:{display:"flex",flexDirection:"column",marginBottom:16},children:[e.jsx("div",{style:{padding:"8px 12px 10px",fontSize:12,fontWeight:600,color:"#ffffff",letterSpacing:"0.05em"},children:t.groupLabel}),t.items.map(r=>{const d=r.slug===n;return e.jsx(V,{to:`/docs/${r.slug}`,"aria-current":d?"page":void 0,onClick:()=>window.scrollTo(0,0),style:{height:36,textDecoration:"none",display:"flex",alignItems:"center",borderRadius:6,padding:"8px 12px",cursor:"pointer",background:d?"rgba(43, 222, 94, 0.12)":"transparent",color:d?"#2BDE5E":"rgba(255,255,255,0.7)",fontSize:14,fontWeight:d?500:400},children:r.label},r.slug)})]},i))]}),e.jsxs("div",{style:{flex:1,minWidth:0,padding:s?"32px 20px 80px":"40px 48px 80px"},children:[s&&e.jsx("div",{style:{marginBottom:24},children:e.jsx("select",{value:n,onChange:t=>g(t.target.value),style:{width:"100%",padding:"10px 12px",borderRadius:8,background:"#141414",color:"#fff",border:"1px solid rgba(255,255,255,0.16)"},children:h.map(t=>e.jsx("option",{value:t.slug,children:t.label},t.slug))})}),e.jsx("h1",{style:{fontSize:28,fontWeight:700,color:"#FFFFFF",margin:"0 0 28px 0",lineHeight:"36px"},children:a.title}),e.jsx(W,{content:a.markdown}),e.jsxs("div",{style:{display:"flex",justifyContent:"space-between",alignItems:"center",marginTop:56},children:[y?e.jsxs("button",{type:"button",onClick:()=>g(y.slug),style:{background:"none",border:"none",cursor:"pointer",display:"flex",alignItems:"center",gap:6,color:"rgba(255,255,255,0.75)",fontSize:14},children:[e.jsx("span",{children:"‹"}),e.jsx("span",{children:y.label})]}):e.jsx("span",{}),b?e.jsxs("button",{type:"button",onClick:()=>g(b.slug),style:{background:"none",border:"none",cursor:"pointer",display:"flex",alignItems:"center",gap:6,color:"rgba(255,255,255,0.75)",fontSize:14},children:[e.jsx("span",{children:b.label}),e.jsx("span",{children:"›"})]}):e.jsx("span",{})]})]}),!s&&u.length>0&&e.jsxs("div",{style:{position:"sticky",top:72,width:224,flexShrink:0,height:"calc(100vh - 72px)",overflowY:"auto",padding:"40px 24px 40px 16px"},children:[e.jsxs("div",{style:{display:"flex",alignItems:"center",gap:8,marginBottom:16},children:[e.jsx("img",{src:Y,alt:"",style:{width:20,height:20}}),e.jsx("span",{style:{fontSize:13,fontWeight:500,color:"rgba(255,255,255,0.5)",letterSpacing:"0.05em"},children:"CONTENTS"})]}),e.jsx("div",{style:{display:"flex",flexDirection:"column",gap:8},children:u.map((t,i)=>{const r=t.id===w,d=t.id===T;return e.jsx("button",{type:"button",onClick:()=>L(t.id),onMouseEnter:()=>k(t.id),onMouseLeave:()=>k(""),style:{background:"none",border:"none",cursor:"pointer",textAlign:"left",fontSize:13,fontWeight:r?500:400,color:r?"#2BDE5E":d?"rgba(255,255,255,0.88)":"rgba(255,255,255,0.5)",lineHeight:"20px",padding:0,paddingLeft:t.level===3?14:0},children:t.text},i)})})]})]}),e.jsx(F,{}),E&&e.jsx("div",{style:{position:"fixed",inset:0,background:"rgba(0,0,0,0.65)",zIndex:9999,display:"flex",justifyContent:"center",alignItems:"flex-start",paddingTop:120},onClick:()=>v(!1),children:e.jsxs("div",{style:{width:560,maxWidth:"90vw",background:"#141414",border:"1px solid rgba(255,255,255,0.14)",borderRadius:12,overflow:"hidden"},onClick:t=>t.stopPropagation(),children:[e.jsxs("div",{style:{display:"flex",alignItems:"center",padding:"12px 16px"},children:[e.jsx("img",{src:K,alt:"",style:{width:16,height:16,opacity:.6}}),e.jsx("input",{ref:C,type:"text",value:I,onChange:t=>A(t.target.value),onKeyDown:j,placeholder:"Search documentation…",style:{flex:1,marginLeft:12,background:"transparent",border:"none",outline:"none",color:"#fff",fontSize:14}})]}),e.jsxs("div",{style:{maxHeight:380,overflowY:"auto"},children:[I&&m.length===0&&e.jsx("div",{style:{padding:"24px 16px",textAlign:"center",color:"rgba(255,255,255,0.45)",fontSize:14},children:"No results found"}),m.map((t,i)=>e.jsxs("button",{type:"button",onClick:()=>S(t.slug),style:{display:"block",width:"100%",padding:"10px 16px",background:i===R?"rgba(255,255,255,0.08)":"transparent",border:"none",textAlign:"left",cursor:"pointer"},children:[e.jsx("div",{style:{color:"#fff",fontSize:14,fontWeight:500,marginBottom:3},children:t.title}),e.jsx("div",{style:{color:"rgba(255,255,255,0.45)",fontSize:12,whiteSpace:"nowrap",overflow:"hidden",textOverflow:"ellipsis"},children:t.snippet})]},t.slug))]})]})})]})};export{$ as default};
