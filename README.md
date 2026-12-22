# VeriPR — Grounded PR Reviewer & Safe-Patch Agent

**Track:** Track 02 — Engineering at Enterprise Scale (`Future AGI Hacks`)  
**Stack:** Python 3.12 · OpenAI-compatible Tool-Calling Agent · FastAPI + Vanilla Web Studio · SQLite Repo Memory · Future AGI `traceAI` (`fi-instrumentation-otel`, `traceai-openai`) + `ai-evaluation`

---

## Problem Solved

Engineering teams waste hours triaging pull requests while standard AI reviewers either give generic lint advice, ignore team rules, hallucinate line numbers or nonexistent symbols, or risk proposing unsafe edits. **VeriPR** inspects real git diffs and GitHub PRs against your team's own rules (`.veripr/rules.json`), forces every finding to quote verbatim code and cite tool observations, validates claims with **Future AGI Evals**, and requires **explicit human approval** before applying any patch or posting to GitHub.

---

## How VeriPR Avoids Hallucinating

VeriPR prevents and catches hallucinations through four sequential verification layers before any finding reaches a developer: first, every repository tool call (`inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`) records an immutable `[[obs-xxxxxx]]` ID in an `ObservationLedger`, and findings or summaries citing missing or failed IDs are quarantined (`quarantined_citation`). Second, the agent never picks line numbers from memory—it quotes `existing_code` verbatim, which VeriPR deterministically anchors against new-side diff hunks, full file contents, old-side hunks, and unique cross-file matches (running at most one focused re-location pass before hard-quarantining unlocatable claims as `quarantined_ungrounded`). Third, a conservative diff-proof fact-checker filters claims contradicted by the diff while protecting security, memory-safety, and concurrency issues (`quarantined_fact_check`). Fourth, Future AGI `ai-evaluation` (`faithfulness`, `groundedness`, and `contradiction_detection`) pairs with deterministic backticked-symbol checking (`missing_backticked_symbols`) to quarantine unfaithful claims (`quarantined_eval`), while every fix requires passing `git apply --check` and explicit human approval.

---

## Architecture

```text
Git Diff / GitHub PR
   │
   ├─► 1. TeamRuleEngine (.veripr/rules.json + security content sniffer)
   ├─► 2. Tool-Calling Agent + SQLite Repo Memory (cites [[obs-xxxxxx]])
   ├─► 3. Deterministic Quote Anchor + Unique Cross-File Relocation + Hard Quarantine
   ├─► 4. Future AGI ai-evaluation Gate + Backticked-Symbol Check
   ├─► 5. Conservative Diff-Proof Fact-Checker
   └─► 6. Human-in-the-Loop Gate (git apply --check + Approve / Reject → Repo Memory)
```

- **OpenCodeReview-faithful Web Viewer (`veripr serve`):** Light/dark adaptive UI featuring sticky frosted breadcrumb navigation, repository search, repo session history, session diff comparison (`New`, `Persisting`, `Resolved`, `Not reviewed`), interactive `Review` & `Analysis & OTel Traces` tabs, coverage/anti-hallucination stats, Severity/Category/Gate filter chips, numbered `Existing Code` vs `Suggested Change` diff panels, interactive `[[obs-xxxxxx]]` Evidence Ledger links, standalone `Export HTML`, and Human-in-the-Loop patch approval/application.
- **Traced end-to-end with Future AGI `traceAI`:** `fi_instrumentation.register` (`ProjectType.OBSERVE`) + `OpenAIInstrumentor` + OpenTelemetry stage spans (`veripr.review`, `rules.match`, `llm.agent_round`, `tool.*`, `anchor.resolve`, `eval.finding`, `fact_check.execute`) with automatic `force_flush()` / `shutdown()` on CLI exit.
- **Reverse-engineered & hardened from real OSS:** Built after inspecting [alibaba/open-code-review](https://github.com/alibaba/open-code-review) (`v1.14.17`) — adapting deterministic quote anchoring, LCS patch diffs, DNS-rebinding `Host` allowlists, and `[[obs-xxxxxx]]` citation checks while fixing unanchored line-0 leakage and adding Future AGI eval gating + HITL patch control.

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
```

### 2. Configure `.env`

```bash
cp .env.example .env
```

Edit `.env` (never committed — ignored by `.gitignore`):

```env
# Any OpenAI-compatible provider (OpenAI, Gemini OpenAI endpoint, Groq, OpenRouter, Ollama)
VERIPR_API_KEY=your_llm_api_key
VERIPR_BASE_URL=https://api.openai.com/v1
VERIPR_MODEL=gpt-4o-mini

# Future AGI Tracing & Evals
FI_API_KEY=your_future_agi_api_key
FI_SECRET_KEY=your_future_agi_secret_key
FI_PROJECT_NAME=veripr-hackathon
```

### 3. Run Live (CLI + Web Studio)

```bash
# Check environment, provider config, LLM connectivity, and Future AGI OpenTelemetry status
veripr doctor --probe
veripr config show
veripr config set --preset openrouter VERIPR_API_KEY=your_key

# Review uncommitted workspace changes, staged changes, or any GitHub repository URL directly
veripr review --repo /path/to/repo --mode workspace
veripr review --repo https://github.com/owner/repo
veripr review --pr owner/repo#123

# Full-repository audit (works on clean repos with zero uncommitted diffs)
veripr scan --repo https://github.com/owner/repo --max-files 12

# Inspect saved repositories, sessions, diffs, compare runs, approve/reject, apply patches, or export HTML
veripr repos
veripr sessions list
veripr sessions show <run_id> --evidence --spans
veripr sessions compare <before_run_id> <after_run_id>
veripr sessions export <run_id> --out report.html
veripr decide <run_id> <finding_id> --decision approved
veripr apply-patch <run_id> <finding_id>
veripr post-github <run_id> --pr owner/repo#123

# Launch the VeriPR Web Portal & Studio (http://127.0.0.1:8787)
# Includes: Landing (/), Benchmark (/benchmark), Docs (/docs), Blog (/blog), and Live Studio (/studio)
veripr serve
```

### 4. Run Tests & Eval Benchmark

```bash
veripr eval
pytest -v
```

---

## Future AGI Tracing & Evals (What We Fixed From Evals)

Running `veripr eval` over [benchmarks/pr_eval_dataset.json](benchmarks/pr_eval_dataset.json) measures naive ungrounded output vs. VeriPR's 4-layer gate:

| Metric | Naive Baseline | VeriPR |
|---|---:|---:|
| Candidate findings evaluated | 4 | 4 |
| True positives kept | 2 / 2 | **2 / 2** (incl. cross-file relocation) |
| False-positive / hallucination rate | 50% (2 / 4) | **0% (0 / 4)** |
| Hallucinations caught & quarantined | 0 / 2 | **2 / 2** |

### Concrete issues caught & fixed during build

1. **`contradiction_detection` score polarity inversion:** On our initial benchmark run, `veripr_true_positives_kept` dropped to `0 / 2` because `ai-evaluation`'s `ContradictionDetection` returns `1.0` for *"No contradictions detected"* and `0.0` when contradicted, whereas our first gate checked `score >= 0.7`. Inverting the gate (`fi_contra < 0.5`) restored `2 / 2` recall with `0` leaked hallucinations.
2. **Code identifier tokenization & fabricated symbols:** Local prose NLI word overlap scored valid code comments conservatively (`0.40`) while allowing real-line findings that hallucinated nonexistent symbols (`` `verify_jwt_token` ``) to pass anchoring. Adding deterministic `missing_backticked_symbols` grounding in `veripr/evaluation.py` reliably traps invented API/symbol hallucinations.
3. **CLI OpenTelemetry span flushing & Turing cloud routing:** Added `force_flush()` / `atexit.register(shutdown_telemetry)` so short-lived CLI runs flush `BatchSpanProcessor` traces, and routed Turing cloud evals to `"groundedness"` and `"is_factually_consistent"` with local fallback.

*(Add screenshots of your live Future AGI Cloud traces and eval runs in `docs/screenshots/` before final hackathon submission.)*
