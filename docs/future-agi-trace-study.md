# Future AGI Trace-Driven Failure Study & Integration Evidence

This document records VeriPR's live **Future AGI `traceAI` + `turing` evals** evidence, transparent fallback disclosures, documented trace-driven failures & general fixes, and the full progression across all 4 real public PR benchmark stages on `gemini-3.5-flash-lite`.

## 1. Live Future AGI Evidence

- **Projects:** `veripr-hackathon` (Studio / CLI / E2E) and `veripr-public-pr-benchmark` (24-PR benchmark)
- **Instrumentation:** `fi-instrumentation-otel` + `traceai-openai` exporting `veripr.review`, `llm.agent_round`, `tool.*`, `anchor.resolve`, `eval.finding` (with `fi.eval.check_label`, `fi.eval.turing_used`, `fi.eval.rate_limited`, `fi.eval.fallback_reason`, `fi.eval.faithfulness`, `fi.eval.groundedness`), `fact_check.execute`, plus token/cost attributes (`veripr.prompt_tokens`, `veripr.completion_tokens`, `veripr.total_tokens`, `veripr.estimated_cost_usd`).
- **Genuine Live `turing_flash` Evaluations Recorded:**
  - **6 / 6 `turing` evals** (`0` local fallbacks, `0` unavailable) in [`benchmarks/last_e2e_report.json`](../benchmarks/last_e2e_report.json) (`trace_ids`: `74ee1eba8ba04defa8deced973e3bc43`, `b343bb655ec64a60b81a8d76b821d836`, `ec1f883209b44898b2da0e679034c7a6`, `1dcafac5661d45c99f65d6955501afd1`, `191391d81e094b7b85d63a39b43ed717`, `07c654cfcea64326b01c7986085d30b3`).
  - **4 `turing` evals** in [`benchmarks/public_pr_results_before.json`](../benchmarks/public_pr_results_before.json) (`marshmallow #1309` trace `64d50298d14e4834a64db65e4acb149d`, `vllm #51695` trace `8b4c506d5f3742798c604120a4071090`).
- **Visible Rate-Limit Fallback (`HTTP 429`):**
  - Subsequent consecutive 24-PR runs hit Future AGI's `1,000/day` evaluation quota (`reset_at: "2026-12-23T13:43:46.585613+00:00"`).
  - VeriPR **never fakes `turing` labels**: [`veripr/evaluation.py`](../veripr/evaluation.py) parses `reset_at` into `fallback_reason`, sets `details["turing_rate_limited"] = True`, emits `check_label = "local fallback"`, caches a `120s` in-process cooldown to prevent retry storms, and surfaces `rate_limited` / `fallback_reason` in `veripr doctor --probe` and Studio UI.

## 2. Trace-Driven Failures Captured & General Fixes Applied

### Fixed in `3a5145a` (Zero Benchmark-Specific Logic)
1. **Unhandled `ValidationError` on `submit_finding` (`DataDog/integrations-core #21294`):** LLM passed `category="robustness"`, crashing the run. Fixed via `_normalize_category` / `_normalize_severity` and defensive `try/except` in [`veripr/agent.py`](../veripr/agent.py).
2. **Gemini HTTP `400` missing `thought_signature` (`Hardonian/Foundry #18`):** Multi-tool turn lacked `extra_content.google.thought_signature`. Fixed via `_extract_tool_call_extra_content` and `_sanitize_messages_for_gemini` (Gemini endpoints only; preserves real signatures).
3. **Duplicate identical finding emissions (`marshmallow #1309`):** Fixed via per-run `(path, existing_code.strip(), title.strip().lower())` deduplication.

### Fixed in `9bc2eb9` (Dev-Split Root Causes Only — Held-Out Split Untouched)
1. **Combined citation string (`dateutil/dateutil #30`):** LLM emitted `"[[obs-000003]], [[obs-000004]], [[obs-000005]]"` as a single list item, causing `quarantined_citation`. Fixed via `_normalize_citation_ids()` in [`veripr/agent.py`](../veripr/agent.py), which splits multiple `obs-\d+` tokens while preserving invalid/fabricated strings so they still fail closed.
2. **Local fallback `contradiction_detection` heuristic false positive (`Hardonian/Foundry #18`):** Root cause observed in `fi/evals/metrics/hallucination/nli.py`: when `transformers` NLI is absent, the fallback heuristic compares word negation asymmetry (`not`/`None`), flagging valid Python code findings as `0.00` contradiction. Fixed in [`veripr/evaluation.py`](../veripr/evaluation.py) by checking `_local_nli_model_available()`, marking the fallback score `heuristic_advisory: true` while still logging it, keeping `turing` and deterministic omission/symbol gates blocking (`12/12 TP, 0 FP, 12/12 traps caught` on `benchmarks/pr_eval_dataset.json`).
3. **Manual adjudication & equivalent inputs (`c67b33d`, `9bc2eb9`):** All 24 PRs were manually inspected against both bug diffs and fix diffs in [`benchmarks/adjudications.json`](../benchmarks/adjudications.json) with a locked 12 `dev` / 12 `held_out` split, kept strictly separate from auto-extracted metadata in [`benchmarks/real_public_prs.json`](../benchmarks/real_public_prs.json). Old `afb03fe` results are preserved verbatim in [`benchmarks/public_pr_results_archive_afb03fe.json`](../benchmarks/public_pr_results_archive_afb03fe.json). Plain Baseline now receives equivalent context (`raw_diff` + `±60`-line surrounding `bug_commit_sha` file context, avg `18,699` chars).

## 3. Complete Honest Progression Across All 24 Real Public PRs (`gemini-3.5-flash-lite`)

| Stage | Baseline Input | Scorer | Runs | Bugs Found (mean ± std) | `pass@k` | False Alarms / run | Crash Errors | Check Labels | Total Tokens | Est. Cost (USD)* |
|---|---|---|---:|---|---:|---:|---:|---|---:|---:|
| **VeriPR Before (`e462f31`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 1 / 24 | 1.0 | **2** | `4 turing` | 270,657 | — |
| **Plain Baseline (Before)** | Raw diff | Keywords + target | 1 | `2 / 24` (`8.33%`) | 2 / 24 | 1.0 | 0 | n/a | 61,470 | — |
| **VeriPR After Fix (`3a5145a`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 1 / 24 | 0.0 | **0** | `1 local fallback` (429) | 290,056 | — |
| **VeriPR Full Checkout (`afb03fe`)** | Raw diff (asym.) | Auto fix-diff | 2 | `0.0 ± 0.0` (`0.0%`) | 0 / 24 | `0.5 ± 0.71` | **0** | `local fallback` (429) | 591,406 | `$0.0642` |
| **Plain Baseline (`afb03fe`)** | Raw diff (asym.) | Auto fix-diff | 2 | `0.0 ± 0.0` (`0.0%`) | 0 / 24 | `3.5 ± 0.71` | 0 | n/a | 123,096 | `$0.0126` |
| **VeriPR Equivalent (`9bc2eb9`)** | **Diff + ±60L ctx** | **Adjudicated (24/24)** | **2** | **`4.5 ± 2.12` (`18.75%`)** | **`8 / 24`** | **`1.5 ± 0.71`** | **0** | `26 local fallback` (429) | **817,599** | **`$0.0891`** |
| **Plain Baseline Equivalent** | **Diff + ±60L ctx** | **Adjudicated (24/24)** | **2** | **`2.0 ± 0.0` (`8.33%`)** | **`2 / 24`** | **`2.0 ± 0.0`** | 0 | n/a | **310,355** | **`$0.0314`** |
| *VeriPR Equivalent (legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *2* | *`3.0 ± 1.41` (`12.5%`)* | *`6 / 24`* | *`3.0 ± 0.0`* | *0* | *`26 local fallback`* | *817,599* | *`$0.0891`* |
| *Plain Baseline (legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *2* | *`0.5 ± 0.71` (`2.08%`)* | *`1 / 24`* | *`5.0 ± 0.0`* | *0* | *n/a* | *310,355* | *`$0.0314`* |

\* *Estimated from published per-1M rates (`gemini-3.5-flash-lite`: `$0.10` input / `$0.40` output). In the new run, VeriPR consumed `793,243` prompt + `24,356` completion tokens; Baseline consumed `308,980` prompt + `1,375` completion tokens.*

### Dev (12) vs. Held-Out (12) Split (Adjudicated Strict Scorer, 2× Runs)

| Split | VeriPR Found (mean ± std) | VeriPR Recall | VeriPR False Alarms | Baseline Found (mean ± std) | Baseline Recall | Baseline False Alarms |
|---|---|---:|---:|---|---:|---:|
| **Dev (12)** | `3.5 ± 0.71` | `29.16%` | `1.0 ± 0.0` | `2.0 ± 0.0` | `16.67%` | `2.0 ± 0.0` |
| **Held-Out (12)** | **`1.0 ± 1.41`** | **`8.34%`** | **`0.5 ± 0.71`** | **`0.0 ± 0.0`** | **`0.0%`** | **`0.0 ± 0.0`** |
| **Overall (24)** | **`4.5 ± 2.12`** | **`18.75%`** | **`1.5 ± 0.71`** | **`2.0 ± 0.0`** | **`8.33%`** | **`2.0 ± 0.0`** |

## 4. Honest Limitations & Remaining Weaknesses

1. **Absolute tokens increased on VeriPR (`591k → 817k`, `+38.2%`):** Pre-seeding up to `14,000` chars of diff hunks into Round 1's `user` message saved a round trip but caused every later round (2–5) to re-send that full `user` message. However, once Plain Baseline received equivalent surrounding file context (`123k → 310k`), VeriPR's **relative** token overhead dropped from **`4.80×` → `2.63×`** (cost ratio **`5.07×` → `2.83×`**).
2. **Known lexical-matcher caveat:** Automated keyword/line scoring still produces occasional imperfect credit — e.g. in Run 2, Baseline's `DataDog #21294` finding (`"Type hinting syntax compatibility issue"` at line 30) matched adjudicated keywords despite missing the `int(v)` non-numeric suffix crash, and VeriPR's `werkzeug #1540` finding titled `"Traceback cycle detection logic review"` matched on the target function/line context.
3. **Future AGI Turing rate limit (`HTTP 429`):** All 26 evaluations in the 2×24 run transparently fell back to `local fallback` (`reset_at: 2026-12-23T13:43:46.585613+00:00`). Live `turing_flash` scoring remains evidenced by the saved `6/6` E2E run and `4` earlier benchmark evals.
4. **Paired buggy-vs-fixed Docker audit pending daemon restart:** `scripts/run_original_tests_audit.py` and `_run_paired_repo_tests_in_docker()` are implemented and unit-tested, but Docker Desktop's engine pipe (`npipe:////./pipe/dockerDesktopLinuxEngine`) was stopped during this session. [`benchmarks/original_tests_results.json`](../benchmarks/original_tests_results.json) therefore retains the last live audited buggy-commit counts (`passed: 3`, `failed: 1`, `skipped_missing_deps: 4`, `skipped_timeout: 1`, `skipped_no_tests: 4`, `skipped_env_unsupported: 10`, `skipped_image_not_built: 1`).
5. **High variance across runs on small model:** With `runs=2` on `gemini-3.5-flash-lite`, VeriPR's `held_out` recall varied between `0/12` (Run 1) and `2/12` (Run 2 — catching `sympy #30882` and `celery #10769`).
