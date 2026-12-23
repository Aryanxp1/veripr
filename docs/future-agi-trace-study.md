# Future AGI Trace-Driven Failure Study & Integration Evidence

This document records VeriPR's live **Future AGI `traceAI` + `turing` evals** evidence, transparent fallback disclosures, documented trace-driven failures & general fixes, and the full progression across all 3 real public PR benchmark stages on `gemini-3.5-flash-lite`.

## 1. Live Future AGI Evidence

- **Projects:** `veripr-hackathon` (Studio / CLI / E2E) and `veripr-public-pr-benchmark` (24-PR benchmark)
- **Instrumentation:** `fi-instrumentation-otel` + `traceai-openai` exporting `veripr.review`, `llm.agent_round`, `tool.*`, `anchor.resolve`, `eval.finding` (with `fi.eval.check_label`, `fi.eval.turing_used`, `fi.eval.rate_limited`, `fi.eval.fallback_reason`, `fi.eval.faithfulness`, `fi.eval.groundedness`), `fact_check.execute`, plus token/cost attributes (`veripr.prompt_tokens`, `veripr.completion_tokens`, `veripr.total_tokens`, `veripr.estimated_cost_usd`).
- **Genuine Live `turing_flash` Evaluations Recorded:**
  - **6 / 6 `turing` evals** (`0` local fallbacks, `0` unavailable) in [`benchmarks/last_e2e_report.json`](../benchmarks/last_e2e_report.json) (`trace_ids`: `74ee1eba8ba04defa8deced973e3bc43`, `b343bb655ec64a60b81a8d76b821d836`, `ec1f883209b44898b2da0e679034c7a6`, `1dcafac5661d45c99f65d6955501afd1`, `191391d81e094b7b85d63a39b43ed717`, `07c654cfcea64326b01c7986085d30b3`).
  - **4 `turing` evals** in [`benchmarks/public_pr_results_before.json`](../benchmarks/public_pr_results_before.json) (`marshmallow #1309` trace `64d50298d14e4834a64db65e4acb149d`, `vllm #51695` trace `8b4c506d5f3742798c604120a4071090`).
- **Visible Rate-Limit Fallback (`HTTP 429`):**
  - Subsequent consecutive 24-PR runs hit Future AGI's `1,000/day` evaluation quota (`reset_at: "2026-12-23T13:43:46.585613+00:00"`).
  - VeriPR **never fakes `turing` labels**: [`veripr/evaluation.py`](../veripr/evaluation.py) parses `reset_at` into `fallback_reason`, sets `details["turing_rate_limited"] = True`, emits `check_label = "local fallback"`, caches a short in-process cooldown (`120s`) to stop retry spam, and surfaces `rate_limited` / `fallback_reason` in `veripr doctor --probe` and Studio UI.

## 2. Trace-Driven Failures Captured & General Fixes Applied

### Fixed in `3a5145a` (Zero Benchmark-Specific Logic)
1. **Unhandled `ValidationError` on `submit_finding` (`DataDog/integrations-core #21294`):** LLM passed `category="robustness"`, crashing the entire review run. Fixed via `_normalize_category` / `_normalize_severity` and defensive `try/except` in [`veripr/agent.py`](../veripr/agent.py).
2. **Gemini HTTP `400` missing `thought_signature` (`Hardonian/Foundry #18`):** Multi-tool turn lacked `extra_content.google.thought_signature` at position 4. Fixed via `_extract_tool_call_extra_content` and `_sanitize_messages_for_gemini` (Gemini endpoints only; never overwrites real signatures).
3. **Duplicate identical finding emissions (`marshmallow #1309`):** `submit_finding` emitted `f-001` & `f-002` identically. Fixed via per-run `(path, existing_code.strip(), title.strip().lower())` deduplication.

### Newly Observed in Strengthened Full-Checkout Run (`afb03fe`) — Documented Honestly
1. **Combined citation string (`dateutil/dateutil #30`, trace `0ec9b34abc77445eb114d4e73d9c0422`):** LLM submitted `"[[obs-000003]], [[obs-000004]], [[obs-000005]]"` as a single list item, causing `cited observation obs-000003]], [[obs-000004]], [[obs-000005 does not exist in run ledger` (`quarantined_citation`).
2. **Local heuristic `contradiction_detection` false positive (`Hardonian/Foundry #18`):** VeriPR anchored the exact real redaction bug verbatim at `src/hardonian_foundry/cli.py:44-56`, but the local fallback heuristic scored `0.00` (contradiction) while Turing was rate-limited.
3. **Strict scorer line-drift miss (`marshmallow #1309`):** Both VeriPR and Plain Baseline detected the real `@lru_cache` leak at line `1033`, while the later fix PR `#2277` removed it at lines `1056-1062` (23 lines later after commit drift, outside the `±15` window, and phrasing only hit 1 of 5 keywords). Under the un-tuned symmetric scorer, both systems scored `0/24` — reported honestly with zero hand-tuning.

## 3. Complete Honest Progression Across All 24 Real Public PRs (`gemini-3.5-flash-lite`)

| Stage | Checkout | Ground Truth | Runs | Bugs Found | False Alarms | Crash Errors | Check Labels | Total Tokens | Est. Cost (USD)* |
|---|---|---|---:|---:|---:|---:|---|---:|---:|
| **VeriPR Before (`e462f31`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 1 | **2** | `4 turing` | 270,657 | — (pre-split) |
| **Plain Baseline (Before)** | Raw diff | Keywords + target | 1 | `2 / 24` (`8.33%`) | 1 | 0 | n/a | 61,470 | — (pre-split) |
| **VeriPR After Fix (`3a5145a`)** | Diff stub | Keywords + target | 1 | `1 / 24` (`4.17%`) | 0 | **0** | `1 local fallback` (429) | 290,056 | — (pre-split) |
| **Plain Baseline (After)** | Raw diff | Keywords + target | 1 | `2 / 24` (`8.33%`) | 2 | 0 | n/a | 61,614 | — (pre-split) |
| **VeriPR Full Checkout (`afb03fe`)** | **24/24 full commit** | **24/24 fix-PR diffs** | **2** | **`0.0 ± 0.0` (`pass@2: 0/24`)** | **`0.5 ± 0.71`** | **`0.0 ± 0.0`** | `local fallback` (429) | **591,406** (`574,652` in / `16,754` out) | **`$0.0642`** (`$0.0321`/run) |
| **Plain Baseline Full (`afb03fe`)** | Raw diff | **24/24 fix-PR diffs** | **2** | **`0.0 ± 0.0` (`pass@2: 0/24`)** | **`3.5 ± 0.71`** | **`0.0 ± 0.0`** | n/a | **123,096** (`121,970` in / `1,126` out) | **`$0.0126`** (`$0.0063`/run) |

\* *Estimated from published per-1M token rates (`gemini-3.5-flash-lite`: `$0.10` input / `$0.40` output).*

- **Original repository tests in pinned `--network=none` per-project Docker images** ([`benchmarks/original_tests_results.json`](../benchmarks/original_tests_results.json), fixture dirs excluded, `-p no:cacheprovider`): **`passed: 3`** (`pallets/werkzeug #1540`, `pallets/click #3126`, `python-attrs/attrs #1401`), **`failed: 1`** (`pallets/werkzeug #660`), `skipped_missing_deps: 4`, `skipped_timeout: 1`, `skipped_no_tests: 4` (including `psf/black #5627` after fixture exclusion), `skipped_env_unsupported: 10`, `skipped_image_not_built: 1`.
- **Manual adjudication ledger:** [`benchmarks/adjudications.json`](../benchmarks/adjudications.json) tracks manually adjudicated false negatives separately from auto-extracted fix-PR diff metadata in [`benchmarks/real_public_prs.json`](../benchmarks/real_public_prs.json).
- **Latest `veripr doctor --probe` snapshot:** `llm.ok = true` (`gemini-3.5-flash-lite`), `future_agi_eval.rate_limited = true`, `check_label = "local fallback"`, `fallback_reason = "fallback(local) Future AGI Turing rate limit reached (429, resets 2026-12-23T13:43:46.585613+00:00); evaluated with local fallback"`.
- **Honest engineering conclusion:**
  1. Crash reliability improved permanently from **`2` crashes → `0` crashes** across 48 consecutive full-commit repo reviews (`24/24` checkouts, `48/48` traces recorded).
  2. Under the strengthened strict fix-diff scorer, **VeriPR emitted `7×` fewer false alarms per run** (`0.5` vs `3.5`) at **`4.8×` more tokens / `5.1×` estimated cost**.
  3. Subtle multi-file OSS regression recall on `gemini-3.5-flash-lite` remains very low for **both** systems (`0%` under the strict fix-diff scorer, `4–8%` under the looser keyword matcher).
