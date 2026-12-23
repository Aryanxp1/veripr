# Future AGI Trace-Driven Failure Study & Integration Evidence

This document records VeriPR's live **Future AGI `traceAI` + `turing` evals** evidence, transparent fallback disclosures, documented trace-driven failures & general fixes, paired buggy-vs-fixed offline Docker regression evidence, and the full progression across all real public PR benchmark stages.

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
3. **Manual adjudication & equivalent inputs (`c67b33d`, `9bc2eb9`):** All 24 PRs were manually inspected against both bug diffs and fix diffs in [`benchmarks/adjudications.json`](../benchmarks/adjudications.json) with a locked 12 `dev` / 12 `held_out` split, kept strictly separate from auto-extracted metadata in [`benchmarks/real_public_prs.json`](../benchmarks/real_public_prs.json). Old `afb03fe` results are preserved verbatim in [`benchmarks/public_pr_results_archive_afb03fe.json`](../benchmarks/public_pr_results_archive_afb03fe.json), and `e5a1f55` (`gemini-3.5-flash-lite`, 2×24 equivalent inputs) is preserved verbatim in [`benchmarks/public_pr_results_archive_e5a1f55.json`](../benchmarks/public_pr_results_archive_e5a1f55.json). Plain Baseline now receives equivalent context (`raw_diff` + `±60`-line surrounding `bug_commit_sha` file context, avg `18,699` chars).

### Dev-Only General Fixes & Token/Latency Cuts (Post-`e5a1f55`, Held-Out Split Untouched)
1. **Full symbol corpus & builtins (`veripr/evaluation.py`):** Added `"self"` and `"cls"` to `_LANG_BUILTINS` and built deterministic `symbol_corpus` from full `citation_context` + `diff_file.new_content` + `context_text` so valid symbols beyond char 3000 are not falsely quarantined (while fabricated symbols still fail closed and `context_text` stays compact for NLI/Turing).
2. **Prose-safe `symbol_ratio` (`veripr/evaluation.py`):** Added `_extract_claim_code_tokens()` so ordinary English prose words no longer dilute `symbol_ratio` during local fallback evaluations.
3. **Cooldown honoring Turing `reset_at` (`veripr/evaluation.py`):** Added `_compute_rate_limit_cooldown_s()` to honor ISO `reset_at` from Turing `429` responses (bounded `[120s, 3600s]`).
4. **Preseed compaction & batch trace flushing (`veripr/agent.py`, `veripr/benchmark.py`):** Lowered `preseed_inline_budget` (`14000 → 8000` chars), compacted Round-1 pre-seeded diff hunks after Round 1 (`max_old_preseed_chars=1800`) to cut per-run tokens (`408.8k → 385.4k`, `-5.7%`), added a backtick rule to `_SYSTEM_PROMPT`, and added `flush_traces=False` during batch benchmark runs so OTLP flushes once instead of blocking per PR.

## 3. Complete Honest Progression Across All 24 Real Public PRs

| Stage (Model) | Baseline Input | Scorer | Runs | Bugs Found (mean ± std) | `pass@k` | False Alarms / run | Crash Errors | Check Labels | Total Tokens | Est. Cost (USD)* |
|---|---|---|---:|---|---:|---:|---:|---|---:|---:|
| **VeriPR Before (`e462f31`, `gemini-3.5-flash-lite`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 1 / 24 | 1.0 | **2** | `4 turing` | 270,657 | — |
| **Plain Baseline (Before, `gemini-3.5-flash-lite`)** | Raw diff | Keywords + target | 1 | `2 / 24` (`8.33%`) | 2 / 24 | 1.0 | 0 | n/a | 61,470 | — |
| **VeriPR After Fix (`3a5145a`, `gemini-3.5-flash-lite`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 1 / 24 | 0.0 | **0** | `1 local fallback` (429) | 290,056 | — |
| **VeriPR Full Checkout (`afb03fe`, `gemini-3.5-flash-lite`)** | Raw diff (asym.) | Auto fix-diff | 2 | `0.0 ± 0.0` (`0.0%`) | 0 / 24 | `0.5 ± 0.71` | **0** | `local fallback` (429) | 591,406 | `$0.0642` |
| **Plain Baseline (`afb03fe`, `gemini-3.5-flash-lite`)** | Raw diff (asym.) | Auto fix-diff | 2 | `0.0 ± 0.0` (`0.0%`) | 0 / 24 | `3.5 ± 0.71` | 0 | n/a | 123,096 | `$0.0126` |
| **VeriPR Equivalent (`e5a1f55`, `gemini-3.5-flash-lite`)** | Diff + ±60L ctx | Adjudicated (24/24) | 2 | `4.5 ± 2.12` (`18.75%`) | `8 / 24` | `1.5 ± 0.71` | **0** | `26 local fallback` (429) | 817,599 | `$0.0891` |
| **Plain Baseline Equivalent (`e5a1f55`, `gemini-3.5-flash-lite`)** | Diff + ±60L ctx | Adjudicated (24/24) | 2 | `2.0 ± 0.0` (`8.33%`) | `2 / 24` | `2.0 ± 0.0` | 0 | n/a | 310,355 | `$0.0314` |
| *VeriPR Equivalent (`e5a1f55`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *2* | *`3.0 ± 1.41` (`12.5%`)* | *`6 / 24`* | *`3.0 ± 0.0`* | *0* | *`26 local fallback`* | *817,599* | *`$0.0891`* |
| *Plain Baseline Equivalent (`e5a1f55`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *2* | *`0.5 ± 0.71` (`2.08%`)* | *`1 / 24`* | *`5.0 ± 0.0`* | *0* | *n/a* | *310,355* | *`$0.0314`* |
| **VeriPR Equivalent (latest, `gemini-3.1-flash-lite`)\*\*** | **Diff + ±60L ctx** | **Adjudicated (24/24)** | **1** | **`6 / 24` (`25.0%`)** | **`6 / 24`** | **`2.0`** | **0** | `11 local fallback` (429) | **385,405** | **`$0.0416`** |
| **Plain Baseline Equivalent (latest, `gemini-3.1-flash-lite`)\*\*** | **Diff + ±60L ctx** | **Adjudicated (24/24)** | **1** | **`12 / 24` (`50.0%`)** | **`12 / 24`** | **`4.0`** | 0 | n/a | **156,559** | **`$0.0163`** |
| *VeriPR Equivalent (`gemini-3.1-flash-lite`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *1* | *`4 / 24` (`16.67%`)* | *`4 / 24`* | *`4.0`* | *0* | *`11 local fallback`* | *385,405* | *`$0.0416`* |
| *Plain Baseline Equivalent (`gemini-3.1-flash-lite`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *1* | *`6 / 24` (`25.0%`)* | *`6 / 24`* | *`10.0`* | *0* | *n/a* | *156,559* | *`$0.0163`* |

\* *Estimated from published per-1M rates (`$0.10` input / `$0.40` output for both `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`). In `e5a1f55` (2×24), VeriPR consumed `793,243` prompt + `24,356` completion tokens; Baseline consumed `308,980` prompt + `1,375` completion tokens. In the latest `gemini-3.1-flash-lite` run (1×24), VeriPR consumed `375,078` prompt + `10,327` completion tokens; Baseline consumed `154,490` prompt + `2,069` completion tokens.*

\*\* *`runs_requested = 2`, `runs_completed = 1` (Run 2 was stopped at PR 18/24 after >1h due to sequential Gemini call latency and background OTLP span export timeouts). Switched to `gemini-3.1-flash-lite` identically for both VeriPR and Baseline after `gemini-3.5-flash-lite` hit its 500 req/day free-tier cap.*

### Dev (12) vs. Held-Out (12) Split (Adjudicated Strict Scorer)

| Run / Split | VeriPR Found | VeriPR Recall | VeriPR False Alarms | Baseline Found | Baseline Recall | Baseline False Alarms |
|---|---|---:|---:|---|---:|---:|
| **`e5a1f55` (`gemini-3.5-flash-lite`, 2×) — Dev (12)** | `3.5 ± 0.71` | `29.16%` | `1.0 ± 0.0` | `2.0 ± 0.0` | `16.67%` | `2.0 ± 0.0` |
| **`e5a1f55` (`gemini-3.5-flash-lite`, 2×) — Held-Out (12)** | `1.0 ± 1.41` | `8.34%` | `0.5 ± 0.71` | `0.0 ± 0.0` | `0.0%` | `0.0 ± 0.0` |
| **Latest (`gemini-3.1-flash-lite`, 1×) — Dev (12)** | **`4 / 12`** | **`33.33%`** | **`0`** | **`6 / 12`** | **`50.0%`** | **`1`** |
| **Latest (`gemini-3.1-flash-lite`, 1×) — Held-Out (12)** | **`2 / 12`** | **`16.67%`** | **`2`** | **`6 / 12`** | **`50.0%`** | **`3`** |
| **Latest (`gemini-3.1-flash-lite`, 1×) — Overall (24)** | **`6 / 24`** | **`25.0%`** | **`2`** | **`12 / 24`** | **`50.0%`** | **`4`** |

## 4. Paired Buggy-vs-Fixed Offline Docker Audit (`benchmarks/original_tests_results.json`)

Executed live inside `--network=none` Docker (`29.9.3`) with identical pinned per-project images and pytest commands across all `24` PRs (`0` checkout failures, `0` unbuilt images):

| Transition | Count | Cases / Notes |
|---|---:|---|
| **`fail->pass`** | **`4`** | `pallets/werkzeug #1540` (`veripr-bench-werkzeug:py312`), `pallets/click #3126` (`veripr-bench-click:py312`), `python-attrs/attrs #1401` (`veripr-bench-attrs:py312`), `sympy/sympy #30882` (`veripr-bench-sympy:py312`) |
| `fail->fail` | `1` | `pallets/werkzeug #660` (2015 Py2/3 pytest incompatibility) |
| `unsupported` | `10` | `DataDog`, `2× vllm`, `Hardonian/Foundry`, `3× scikit-learn`, `3× celery` |
| `no_regression_tests` | `4` | `flask #2256`, `werkzeug #892`, `psf/black #5627`, `marshmallow #1309` |
| `skipped_missing_deps` | `4` | `pydantic #2364`, `urllib3 #5095`, `psf/black #5039`, `psf/black #5237` |
| `skipped_timeout` | `1` | `dateutil #30` (fix commit timed out at 60s) |

All 4 `fail->pass` transitions returned `returncode=1` on the buggy commit and `returncode=0` on the fixed commit:
- `pallets__werkzeug_pr1540_fix1542`: `pytest -q --no-header -o addopts= -p no:cacheprovider -k test_non_hashable_exception tests/test_debug.py` (`rc 1 -> 0`)
- `pallets__click_pr3126_fix3504`: `pytest -q --no-header -o addopts= -p no:cacheprovider tests/test_shell_completion.py` (`rc 1 -> 0`)
- `python-attrs__attrs_pr1401_fix1417`: `pytest -q --no-header -o addopts= -p no:cacheprovider -k test_hook_generator tests/test_hooks.py` (`rc 1 -> 0`)
- `sympy__sympy_pr30882_fix30986`: `pytest -q --no-header -o addopts= -p no:cacheprovider -k test_monotonic_sign_discontinuous_integer_domain or test_monotonic_sign_safe_functions or test_linear_coeffs sympy/core/tests/test_exprtools.py sympy/solvers/tests/test_solveset.py` (`rc 1 -> 0`)

## 5. Honest Limitations & Remaining Weaknesses

1. **Plain Baseline out-recalled VeriPR on `gemini-3.1-flash-lite` (`50.0%` vs `25.0%`):** When both systems received equivalent `±60L` surrounding file context, Plain Baseline caught `12/24` adjudicated bugs at `156.6k` tokens (`$0.0163`) vs. VeriPR's `6/24` at `385.4k` tokens (`$0.0416`, `2.46×` cost). VeriPR traded recall for noise reduction (`2` vs `4` adjudicated FA, `4` vs `10` auto-fix-diff FA, `0` dev FA) and strict grounding (`dateutil #30` was a genuine bug quarantined by `quarantined_fact_check`; `DataDog #21294` was quarantined by `quarantined_eval`).
2. **Run 2 stopped at PR 18/24 (`runs_completed = 1` of `2` requested):** Running `48` sequential full-repo LLM reviews plus background OTLP span export timeouts exceeded 1 hour, so Run 2 was stopped cleanly while preserving the complete `24/24` Run 1 report verbatim.
3. **Future AGI Turing rate limit (`HTTP 429`):** All `11` evaluations in Run 1 transparently fell back to `local fallback` (Run 1 finished at `13:43:25 UTC`, 21s before Turing's `13:43:46 UTC` quota reset). Live `turing_flash` scoring remains evidenced by the saved `6/6` E2E run and `4` earlier benchmark evals.
4. **Offline Docker coverage gaps:** `10` PRs remain `unsupported` (CUDA, compiled C/Cython, or multi-service environments), `4` hit `skipped_missing_deps`, `4` have `no_regression_tests`, `1` hit `fail->fail`, and `1` timed out (`skipped_timeout`).
5. **Known lexical-matcher caveat:** Automated keyword/line scoring still produces occasional imperfect credit — e.g. in `e5a1f55` Run 2, Baseline's `DataDog #21294` finding matched adjudicated keywords despite missing the `int(v)` non-numeric suffix crash, and VeriPR's `werkzeug #1540` finding matched on target function/line context.
6. **High variance across runs on small models:** With `runs=2` in `e5a1f55` (`gemini-3.5-flash-lite`), VeriPR's `held_out` recall varied between `0/12` (Run 1) and `2/12` (Run 2). Single-run `gemini-3.1-flash-lite` numbers should be read with that variance caveat in mind.
