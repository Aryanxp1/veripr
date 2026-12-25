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
| **VeriPR Equivalent (`0ce001f`, `gemini-3.1-flash-lite`)\*\*** | Diff + ±60L ctx | Adjudicated (24/24) | 1 | `6 / 24` (`25.0%`) | `6 / 24` | `2.0` | **0** | `11 local fallback` (429) | 385,405 | `$0.0416` |
| **Plain Baseline Equivalent (`0ce001f`, `gemini-3.1-flash-lite`)\*\*** | Diff + ±60L ctx | Adjudicated (24/24) | 1 | `12 / 24` (`50.0%`) | `12 / 24` | `4.0` | 0 | n/a | 156,559 | `$0.0163` |
| *VeriPR Equivalent (`0ce001f`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *1* | *`4 / 24` (`16.67%`)* | *`4 / 24`* | *`4.0`* | *0* | *`11 local fallback`* | *385,405* | *`$0.0416`* |
| *Plain Baseline Equivalent (`0ce001f`, legacy scorer)* | *Diff + ±60L ctx* | *Auto fix-diff* | *1* | *`6 / 24` (`25.0%`)* | *`6 / 24`* | *`10.0`* | *0* | *n/a* | *156,559* | *`$0.0163`* |
| **VeriPR Equivalent (`10f52f9`, `gemini-3.5-flash-lite`)\*\*\*** | Identical 18.7k ctx | Adjudicated (24/24) | 3 | `6.0 ± 1.73` (`25.0%`, var `3.0`) | `10 / 24` | `0.67 ± 0.58` | `3.67` (429) | `21 turing`, `8 fallback`, `0 unv.` | 1,317,707 | `$0.1520` |
| **Plain Baseline Equivalent (`10f52f9`, `gemini-3.5-flash-lite`)\*\*\*** | Identical 18.7k ctx | Adjudicated (24/24) | 3 | `4.0 ± 1.73` (`16.67%`, var `3.0`) | `6 / 24` | `3.0 ± 4.36` | `4.33` (429) | n/a | 482,416 | `$0.0818` |
| *VeriPR Equivalent (`10f52f9`, legacy scorer)* | *Identical 18.7k ctx* | *Auto fix-diff* | *3* | *`4.67 ± 1.53` (`19.44%`)* | *`8 / 24`* | *`2.0 ± 1.0`* | *`3.67` (429)* | *`21 turing`, `8 fallback`* | *1,317,707* | *`$0.1520`* |
| *Plain Baseline Equivalent (`10f52f9`, legacy scorer)* | *Identical 18.7k ctx* | *Auto fix-diff* | *3* | *`1.0 ± 1.73` (`4.17%`)* | *`3 / 24`* | *`7.0 ± 3.61`* | *`4.33` (429)* | *n/a* | *482,416* | *`$0.0818`* |
| **VeriPR Equivalent (`v0.2.0` fresh, `gemini-3.5-flash-lite`)\*\*\*\*** | **Identical 18.7k ctx** | **Adjudicated (24/24)** | **3** | **`6.67 ± 4.16` (`27.78%` all / `36.11%` succ-only, var `17.33`)** | **`12 / 24`** | **`1.67 ± 0.58`** | **`18/72` (`75.0%` cov, 429)** | **`28 turing`, `9 fallback`, `0 unv.`** | **1,185,134** | **`$0.1273`** |
| **Plain Baseline Equivalent (`v0.2.0` fresh, `gemini-3.5-flash-lite`)\*\*\*\*** | **Identical 18.7k ctx** | **Adjudicated (24/24)** | **3** | **`2.33 ± 1.15` (`9.72%` all / `15.0%` succ-only, var `1.33`)** | **`3 / 24`** | **`0.67 ± 0.58`** | **`19/72` (`73.61%` cov, 429)** | n/a | **335,145** | **`$0.0340`** |
| *VeriPR Equivalent (`v0.2.0` fresh, legacy scorer)* | *Identical 18.7k ctx* | *Auto fix-diff* | *3* | *`6.0 ± 3.61` (`25.0%`)* | *`11 / 24`* | *`2.67 ± 0.58`* | *`18/72` (429)* | *`28 turing`, `9 fallback`* | *1,185,134* | *`$0.1273`* |
| *Plain Baseline Equivalent (`v0.2.0` fresh, legacy scorer)* | *Identical 18.7k ctx* | *Auto fix-diff* | *3* | *`0.0 ± 0.0` (`0.0%`)* | *`0 / 24`* | *`4.0 ± 2.65`* | *`19/72` (429)* | *n/a* | *335,145* | *`$0.0340`* |

\* *Estimated from published per-1M rates (`$0.10` input / `$0.40` output for both `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`). In `e5a1f55` (2×24), VeriPR consumed `793,243` prompt + `24,356` completion tokens; Baseline consumed `308,980` prompt + `1,375` completion tokens. In `0ce001f` (archived verbatim at [`benchmarks/public_pr_results_archive_0ce001f.json`](../benchmarks/public_pr_results_archive_0ce001f.json)), VeriPR consumed `375,078` prompt + `10,327` completion tokens; Baseline consumed `154,490` prompt + `2,069` completion tokens. In `10f52f9` (archived verbatim at [`benchmarks/public_pr_results_archive_10f52f9.json`](../benchmarks/public_pr_results_archive_10f52f9.json), `2026-12-25T20:16:05Z`), VeriPR consumed `1,250,118` prompt + `67,589` completion tokens; Baseline consumed `370,500` prompt + `111,916` completion tokens. In `v0.2.0` fresh (`2026-12-25T21:41:34Z`), VeriPR consumed `1,155,999` prompt + `29,135` completion tokens; Baseline consumed `333,669` prompt + `1,476` completion tokens.*

\*\* *`0ce001f`: `runs_requested = 2`, `runs_completed = 1` (Run 2 was stopped at PR 18/24 after >1h due to sequential Gemini call latency and background OTLP span export timeouts).*

\*\*\* *`10f52f9`: `runs_requested = 3`, `runs_completed = 3` (`24/24` full-commit checkouts, archived at [`benchmarks/public_pr_results_archive_10f52f9.json`](../benchmarks/public_pr_results_archive_10f52f9.json)). Runs 1 & 2 had `0` errors on both systems (Run 1: VeriPR `7/24`, `87.5%` prec, `43.75%` F1, `1` FA, `8 turing`/`4 fallback`; Baseline `6/24`, `42.86%` prec, `31.58%` F1, `8` FA. Run 2: VeriPR `7/24`, `100.0%` prec, `45.16%` F1, `0` FA, `8 turing`/`4 fallback`; Baseline `3/24`, `75.0%` prec, `21.43%` F1, `1` FA). Run 3 hit a Gemini free-tier `HTTP 429` burst (`11/24` VeriPR errors, `13/24` Baseline errors).*

\*\*\*\* *`v0.2.0` fresh (current [`benchmarks/public_pr_results.json`](../benchmarks/public_pr_results.json), `--workers 2`, `max_old_preseed_chars=12000`, bounded 429 backoff, general defect checklist, no held-out edits): `runs_requested = 3`, `runs_completed = 3` (`24/24` full-commit checkouts, identical `18,698.7`-char initial PR context bundle). Runs 1 & 2 had **`100%` coverage (`0` errors)** on both systems (Run 1: VeriPR `8/24`, `88.89%` prec, `48.48%` F1, `1` FA, `10 turing`/`5 fallback`; Baseline `3/24`, `75.0%` prec, `21.43%` F1, `1` FA. Run 2: VeriPR **`10/24`**, `83.33%` prec, **`55.56%` F1**, `2` FA, `14 turing`/`3 fallback`; Baseline `3/24`, `75.0%` prec, `21.43%` F1, `1` FA). Run 3 exhausted the Gemini free-tier **500 RPD quota** (`RESOURCE_EXHAUSTED`, retry delay ~10h20m): VeriPR `6/24` succeeded (`25.0%` cov, `18` err, `2/24` all / `33.33%` succ-only, `50.0%` prec, `14.29%` F1, `2` FA, `4 turing`/`1 fallback`); Baseline `5/24` succeeded (`20.83%` cov, `19` err, `1/24` all / `20.0%` succ-only, `100.0%` prec, `8.0%` F1, `0` FA).*

### Dev (12) vs. Held-Out (12) Split (Adjudicated Strict Scorer)

| Run / Split | VeriPR Found | VeriPR Recall | VeriPR False Alarms | Baseline Found | Baseline Recall | Baseline False Alarms |
|---|---|---:|---:|---|---:|---:|
| **`e5a1f55` (`gemini-3.5-flash-lite`, 2×) — Dev (12)** | `3.5 ± 0.71` | `29.16%` | `1.0 ± 0.0` | `2.0 ± 0.0` | `16.67%` | `2.0 ± 0.0` |
| **`e5a1f55` (`gemini-3.5-flash-lite`, 2×) — Held-Out (12)** | `1.0 ± 1.41` | `8.34%` | `0.5 ± 0.71` | `0.0 ± 0.0` | `0.0%` | `0.0 ± 0.0` |
| **`0ce001f` (`gemini-3.1-flash-lite`, 1×) — Dev (12)** | `4 / 12` | `33.33%` | `0` | `6 / 12` | `50.0%` | `1` |
| **`0ce001f` (`gemini-3.1-flash-lite`, 1×) — Held-Out (12)** | `2 / 12` | `16.67%` | `2` | `6 / 12` | `50.0%` | `3` |
| **`10f52f9` (`gemini-3.5-flash-lite`, 3×) — Dev (12)** | `3.67 ± 0.58` | `30.55%` | `0.33 ± 0.58` | `3.33 ± 0.58` | `27.78%` | `1.0 ± 1.0` |
| **`10f52f9` (`gemini-3.5-flash-lite`, 3×) — Held-Out (12)** | `2.33 ± 1.15` | `19.44%` | `0.33 ± 0.58` | `0.67 ± 1.15` | `5.56%` | `2.0 ± 3.46` |
| **`v0.2.0` fresh (`gemini-3.5-flash-lite`, 3×) — Dev (12)** | **`4.0 ± 1.73`** | **`33.34%`** | **`0.33 ± 0.58`** | **`2.33 ± 1.15`** | **`19.44%`** | **`0.67 ± 0.58`** |
| **`v0.2.0` fresh (`gemini-3.5-flash-lite`, 3×) — Held-Out (12)** | **`2.67 ± 2.52`** | **`22.22%`** | **`1.33 ± 0.58`** | **`0.0 ± 0.0`** | **`0.0%`** | **`0.0 ± 0.0`** |
| **`v0.2.0` fresh (`gemini-3.5-flash-lite`, 3×) — Overall (24)** | **`6.67 ± 4.16`** | **`27.78%` (`36.11%` succ-only)** | **`1.67 ± 0.58`** | **`2.33 ± 1.15`** | **`9.72%` (`15.0%` succ-only)** | **`0.67 ± 0.58`** |

### Per-Case Consistency Across 3 Independent Runs (`v0.2.0` fresh, `gemini-3.5-flash-lite`)

| Case ID | Split | VeriPR (ok/err, hit, FA) | Baseline (ok/err, hit, FA) |
|---|---|---:|---:|
| `pydantic__pydantic_pr2364_fix3819` | `dev` | `3/0`, `0` (`0`) | `3/0`, `0` (`0`) |
| `DataDog__integrations-core_pr21294_fix24807` | `dev` | `3/0`, `0` (`0`) | `3/0`, **`3`** (`0`) |
| `vllm-project__vllm_pr47058_fix50137` | `held_out` | `3/0`, `0` (`2`) | `3/0`, `0` (`0`) |
| `Hardonian__Foundry_pr18_fix20` | `dev` | `3/0`, **`3`** (`0`) | `3/0`, `0` (`0`) |
| `vllm-project__vllm_pr51695_fix54573` | `dev` | `3/0`, **`3`** (`0`) | `3/0`, `0` (`0`) |
| `urllib3__urllib3_pr5095_fix5260` | `held_out` | `2/1`, `1` (`0`) | `2/1`, `0` (`0`) |
| `pallets__flask_pr2256_fix2737` | `held_out` | `3/0`, `0` (`1`) | `2/1`, `0` (`0`) |
| `pallets__werkzeug_pr892_fix1097` | `held_out` | `2/1`, **`2`** (`0`) | `2/1`, `0` (`0`) |
| `pallets__werkzeug_pr660_fix667` | `held_out` | `2/1`, `1` (`0`) | `2/1`, `0` (`0`) |
| `pallets__werkzeug_pr1540_fix1542` | `dev` | `2/1`, `1` (`0`) | `2/1`, `0` (`0`) |
| `pallets__click_pr3126_fix3504` | `dev` | `2/1`, `1` (`0`) | `2/1`, `0` (`0`) |
| `psf__black_pr5039_fix5667` | `dev` | `2/1`, `0` (`0`) | `2/1`, `0` (`2`) |
| `psf__black_pr5237_fix5650` | `held_out` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `psf__black_pr5627_fix5710` | `held_out` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `scikit-learn__scikit-learn_pr31177_fix35736` | `held_out` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `scikit-learn__scikit-learn_pr34157_fix35489` | `held_out` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `scikit-learn__scikit-learn_pr28822_fix29330` | `dev` | `2/1`, `1` (`0`) | `2/1`, `0` (`0`) |
| `sympy__sympy_pr30882_fix30986` | `held_out` | `2/1`, **`2`** (`1`) | `2/1`, `0` (`0`) |
| `celery__celery_pr8903_fix10408` | `held_out` | `2/1`, **`2`** (`0`) | `2/1`, `0` (`0`) |
| `celery__celery_pr7734_fix11106` | `dev` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `celery__celery_pr10769_fix10818` | `held_out` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `marshmallow-code__marshmallow_pr1309_fix2277` | `dev` | `2/1`, **`2`** (`1`) | `2/1`, **`2`** (`0`) |
| `python-attrs__attrs_pr1401_fix1417` | `dev` | `2/1`, `0` (`0`) | `2/1`, `0` (`0`) |
| `dateutil__dateutil_pr30_fix191` | `dev` | `2/1`, `1` (`0`) | `2/1`, **`2`** (`0`) |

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

1. **Run 3 Gemini free-tier daily quota exhaustion in `v0.2.0` fresh (`54/72` VeriPR, `53/72` Baseline coverage):** Runs 1 and 2 completed with **`100%` coverage (`0` errors)** on both systems (`VeriPR 9.0 ± 1.41/24`, `86.11%` prec, `52.02%` F1, `1.5` FA/run vs `Baseline 3.0 ± 0.0/24`, `75.0%` prec, `21.43%` F1, `1.0` FA/run). Run 3 hit Gemini's free-tier **500 requests/day cap** (`RESOURCE_EXHAUSTED`, retry delay ~10h20m), failing `18/24` VeriPR cases and `19/24` Baseline cases. Failed attempts are explicitly reported separately from `successful_only_recall_pct` (`36.11%` vs `15.0%`).
2. **Model-dependent recall reversal and cost trade-off kept visible:** On the earlier `gemini-3.1-flash-lite` archive (`0ce001f`), Plain Baseline out-recalled VeriPR (`12/24` vs `6/24`, `$0.0163` vs `$0.0416`) while emitting `2×` more false alarms (`4` vs `2`). On `v0.2.0` fresh (`gemini-3.5-flash-lite`), VeriPR substantially out-recalled Baseline (`27.78%` vs `9.72%`, held-out `22.22%` vs `0.0%`, `pass@3` `12/24` vs `3/24`) — at **`3.54×` tokens (`3.75×` cost)** and with higher 3-run mean false alarms (`1.67` vs `0.67`/run; `74.07%` vs `83.33%` mean precision, skewed by Run 3's 50% precision across 6 succeeded cases).
3. **Partial Turing rate-limit fallback remains transparent:** In `v0.2.0` fresh (3×24), **`28` evals ran live on Future AGI `turing_flash`**, **`9` transparently fell back to `local fallback`**, and **`0` were `unverified`**. In the earlier `0ce001f` archive, all `11` evals hit Turing `HTTP 429` (`local fallback`).
4. **Offline Docker coverage gaps:** `10` PRs remain `unsupported` (CUDA, compiled C/Cython, or multi-service environments), `4` hit `skipped_missing_deps`, `4` have `no_regression_tests`, `1` hit `fail->fail`, and `1` timed out (`skipped_timeout`).
5. **Known lexical-matcher caveat:** Automated keyword/line scoring still produces occasional imperfect credit — e.g. in `e5a1f55` Run 2, Baseline's `DataDog #21294` finding matched adjudicated keywords despite missing the `int(v)` non-numeric suffix crash, and VeriPR's `werkzeug #1540` finding matched on target function/line context.
6. **High variance across runs on small models:** With `runs=2` in `e5a1f55` (`gemini-3.5-flash-lite`), VeriPR's `held_out` recall varied between `0/12` (Run 1) and `2/12` (Run 2). Single-run `gemini-3.1-flash-lite` numbers should be read with that variance caveat in mind.
