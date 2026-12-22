# VeriPR — Grounded PR Reviewer & Safe-Patch Agent

**Track:** Track 02 — Engineering at Enterprise Scale (`Future AGI Hacks`)  
**Stack:** Python 3.12 · OpenAI-compatible Tool-Calling Agent (Gemini / OpenRouter / Groq / OpenAI / Ollama with automatic cross-provider failover) · FastAPI (SSE streaming + REST) · React 18 + TypeScript + Tailwind/Vite Web Portal & Studio · SQLite Repo Memory · **TrajectDB Trajectory Layer (OTLP `/v1/traces`, ATQL/SQL, CoW Branching & Checkpoints)** · Isolated Git Worktree Sandbox · Future AGI `traceAI` (`fi-instrumentation-otel`, `traceai-openai`) + `ai-evaluation` (`turing` + local)

---

## Problem Solved

Engineering teams waste hours triaging pull requests while standard AI reviewers either emit generic lint advice, ignore team rules, hallucinate line numbers or nonexistent APIs, or suggest unverified edits. **VeriPR** inspects real local diffs, full repositories, and GitHub PR URLs against your team's rules (`.veripr/rules.json`), anchors every finding to verbatim code and immutable tool observations, validates claims with **Future AGI Evals (`turing`)**, tests suggested patches inside an **isolated `git worktree` sandbox**, and enforces **explicit human approval** before applying patches or posting to GitHub.

---

## How VeriPR Avoids Hallucinating

VeriPR prevents and quarantines hallucinations through sequential deterministic and semantic gates before any finding reaches a developer: first, every repository tool call (`inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`) records an immutable `[[obs-xxxxxx]]` ID in `ObservationLedger`, rejecting findings or summary claims with missing, malformed, or failed citations (`quarantined_citation`). Second, models never invent line numbers—VeriPR deterministically resolves quoted `existing_code` across new-side diff hunks, full files, old-side deleted hunks, and unique cross-file locations (running at most one focused re-location pass before hard-quarantining unlocatable or ambiguous claims as `quarantined_ungrounded`). Third, Future AGI `ai-evaluation` (`groundedness`, `is_factually_consistent` on `turing`, plus local `faithfulness` and `contradiction_detection`) pairs with deterministic backticked-symbol validation (`missing_backticked_symbols`) to trap semantic contradictions and invented APIs (`quarantined_eval`). Fourth, a conservative diff-proof fact-checker guards against context contradictions (`quarantined_fact_check`), and every proposed fix can be executed inside a detached `git worktree` sandbox (`py_compile` / `pytest` / `tsc`) before human sign-off.

---

## Architecture

```text
Git Diff / GitHub URL / GitHub PR
   │
   ├─► 1. TeamRuleEngine (.veripr/rules.json + security content sniffer)
   ├─► 2. Tool-Calling Agent + SQLite Repo Memory (cites [[obs-xxxxxx]], SSE streamed)
   ├─► 3. Deterministic Quote Anchor + Unique Cross-File Relocation + Hard Quarantine
   ├─► 4. Future AGI Turing ai-evaluation Gate + Backticked-Symbol Validation
   ├─► 5. Conservative Diff-Proof Fact-Checker
   ├─► 6. Isolated Git Worktree Sandbox Verify + HITL Patch Gate (Approve / Reject → Memory)
   └─► 7. TrajectDB Trajectory Layer (OTLP + Lifecycle Spans/Scores + CoW Branching & Counterfactual Replay)
```

---

## Live Studio & Future AGI Traces Showcase

### Grounded Review, Turing Evals & Isolated Worktree Sandbox Verification
![VeriPR Live Studio Findings and Sandbox Verification](docs/screenshots/studio-live-review.png)

### TrajectDB Trajectory Explorer, Live SQL/ATQL & Counterfactual Branching
![VeriPR Trajectory Explorer and Counterfactual Branching](docs/screenshots/studio-trajectory-explorer.png)

### TrajectDB Observatory (Inverted Crimson-Magenta VeriPR Theme at `:4318` & `/observatory`)
![TrajectDB Observatory UI](docs/screenshots/trajectdb-observatory-4318.png)

### Evidence Ledger & OpenTelemetry / TraceAI Span Waterfall
![VeriPR Evidence Ledger and Trace Waterfall](docs/screenshots/studio-trace-waterfall.png)

### 8-Scenario / 16-Candidate Anti-Hallucination Ablation Benchmark
![VeriPR Benchmark Ablation](docs/screenshots/benchmark-live.png)

### VeriPR Portal Overview
![VeriPR Portal Home](docs/screenshots/portal-hero.png)

---

## Setup & Usage (Reproducible Steps)

### 1. Install

```bash
git clone https://github.com/Aryanxp1/veripr.git
cd veripr

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
# Optional TrajectDB Python SDK (for SQL, OTLP, CoW branching & counterfactual replay):
pip install -e ".[dev,trajectdb]"
```

### 2. Configure `.env`

```bash
cp .env.example .env
```

Or configure cleanly via CLI (never committed — `.env` is ignored by `.gitignore`):

```bash
veripr config providers
veripr config set --preset gemini VERIPR_API_KEY=your_gemini_key FI_API_KEY=your_fi_key FI_SECRET_KEY=your_fi_secret
# Optional automatic failover provider on 429 / 503:
veripr config set VERIPR_FALLBACK_BASE_URL=https://openrouter.ai/api/v1 VERIPR_FALLBACK_MODEL=nvidia/nemotron-3.5-lightning:free VERIPR_FALLBACK_API_KEY=your_openrouter_key
```

### 3. Run Live (CLI + Web Studio)

```bash
# Verify LLM connectivity + Future AGI TraceAI & Turing Evals live
veripr doctor --probe
veripr config show

# Review local workspace/staged/range diffs, any GitHub repository URL, or GitHub PR
veripr review --repo . --mode auto
veripr review --repo https://github.com/Aryanxp1/catizen
veripr review --pr owner/repo#123
veripr review --repo . --dry-run

# Source-prioritized full repository security/quality scan
veripr scan --repo https://github.com/Aryanxp1/catizen --max-files 10

# Inspect repositories, sessions, compare runs, verify patches in isolated git worktree, approve/apply, or export HTML
veripr repos
veripr sessions list
veripr sessions show <run_id> --evidence --spans
veripr sessions compare <before_run_id> <after_run_id>
veripr verify-patch <run_id> <finding_id>
veripr decide <run_id> <finding_id> --decision approved
veripr apply-patch <run_id> <finding_id>
veripr post-github <run_id> --pr owner/repo#123
veripr sessions export <run_id> --out report.html

# Launch VeriPR Portal & Live Studio (http://127.0.0.1:8787)
# Routes: Landing (/), Benchmark (/benchmark), Docs (/docs), Blog (/blog), Live Studio (/studio), Swagger API (/api/docs)
veripr serve

# TrajectDB Trajectory Explorer, OTLP, SQL Queries & Live Counterfactual Branching
veripr trajectdb start              # start local TrajectDB (127.0.0.1:4318 HTTP+OTLP)
veripr trajectdb status             # honest health/SDK/span/branch diagnostics
veripr trajectdb sync               # backfill existing SQLite runs into TrajectDB
veripr trajectdb query "SELECT trace_id, model, conversation_id, status, duration_ms FROM spans LIMIT 10"
veripr trajectdb branch <run_id> --from-step 0 --rule security_api.md
veripr trajectdb demo               # live counterfactual experiment ("What if different model or rule set?")
```

### 4. Run Tests & Eval Benchmark

```bash
veripr eval
pytest -v
```

---

## Future AGI Tracing & Evals (Measured Results & Fixes)

Running `veripr eval` over [benchmarks/pr_eval_dataset.json](benchmarks/pr_eval_dataset.json) (**8 realistic PR/diff scenarios, 16 candidates: 8 true positives + 8 hallucination traps**, evaluated live with Future AGI `turing`):

| System Configuration | Precision | Recall | F1 Score | True Positives Kept | Hallucinations Leaked |
|---|---:|---:|---:|---:|---:|
| **VeriPR Full 4-Layer Gate (`turing` + deterministic)** | **100.00%** | **100.00%** | **100.00%** | **8 / 8** | **0 / 8 (0% leaked)** |
| Anchoring + Ledger Only (no AI eval / symbol trap) | 72.73% | 100.00% | 84.21% | 8 / 8 | 3 / 8 leaked |
| Naive Diff Prompting Baseline | 50.00% | 100.00% | 66.67% | 8 / 8 | 8 / 8 leaked |

### Concrete bugs caught & fixed via traces and evals

1. **`contradiction_detection` score polarity & Turing semantic-contradiction gating:** Initial evals showed local `ContradictionDetection` returning `1.0` when *no* contradictions exist (which earlier logic inverted) AND missing factual diff contradictions (`"missing timeout"` when `timeout=10` was explicitly present in the quoted line — `case-06`). Coupling live Future AGI `turing` (`groundedness` + `is_factually_consistent`) caught `0.00` semantic contradictions that deterministic anchoring alone leaked (`84.21%` -> `100.00%` F1).
2. **Thread-safety & latency in Future AGI eval runs:** Parallelizing `turing` cloud eval calls cut 16-candidate evaluation runtime from ~3 minutes to ~19 seconds while serializing local `fi.evals` heuristics behind `_LOCAL_EVAL_LOCK` prevented concurrent local NLI corruption (`score=0.00` false drops).
3. **Gemini 3.x `thought_signature` preservation & `scan` prioritization:** Live OpenTelemetry traces revealed Gemini 3.5 tool calls attach `extra_content.google.thought_signature` across turns (fixed in `agent.py`), and `load_scan_files` now ranks application source files before `.github/` YAML and configs (`~11.7s` for 10 files in 2 LLM calls).
4. **Built-in symbol allowlist & CLI OpenTelemetry flushing:** Filtering standard Python/TS builtins (`KeyboardInterrupt`, `Exception`, `Error`) prevented valid exception findings from triggering invented-symbol traps, while `force_flush()` / `shutdown_telemetry()` ensured short-lived CLI commands export spans completely.
