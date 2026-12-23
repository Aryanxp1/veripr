# Future AGI Trace-Driven Failure Study

This report documents one real production failure study uncovered by tracing VeriPR end to end with **Future AGI `traceAI` + `turing` evals** on 24 real merged public GitHub PRs (`gemini-3.5-flash-lite`), the general fixes applied (zero benchmark-specific rules), and the honest **before vs. after** results.

## 1. Setup & Tracing Evidence

- **Dataset:** [`benchmarks/real_public_prs.json`](../benchmarks/real_public_prs.json) — 24 merged public GitHub bug-introducing PRs, each paired with a verified later fix PR as ground truth.
- **Model (both systems identical):** `gemini-3.5-flash-lite`
- **Future AGI Observability:** `fi-instrumentation-otel` + `traceai-openai` (`veripr-public-pr-benchmark`) and `ai-evaluation` (`turing_flash` with explicit `check_label`: `turing` / `local fallback` / `unverified`).
- **Artifacts in Git:**
  - **Before:** [`benchmarks/public_pr_results_before.json`](../benchmarks/public_pr_results_before.json) (committed verbatim in Step 2 commit `e462f31`)
  - **After:** [`benchmarks/public_pr_results.json`](../benchmarks/public_pr_results.json) (this commit)

## 2. Real Failures Captured in the Traced Before Run

Across the 24 real public PRs in the initial run (`22 / 24` traces recorded), VeriPR hit **2 run-aborting crashes** and **1 duplicate emission bug**:

### Primary Failure — Unhandled `ValidationError` on `submit_finding` (`DataDog/integrations-core #21294`)
- **PR:** https://github.com/DataDog/integrations-core/pull/21294 (later fixed in [#24807](https://github.com/DataDog/integrations-core/pull/24807))
- **Symptom:** The LLM identified a valid issue and called `submit_finding` with `category="robustness"`.
- **Root cause:** `veripr/agent.py` passed raw LLM strings directly into `Finding(..., category=..., severity=...)`, which are strict Pydantic `Literal[...]` fields.
- **Error recorded in `public_pr_results_before.json`:**
  ```text
  ValidationError: 1 validation error for Finding
  category
    Input should be 'bug', 'security', 'performance', 'maintainability', 'test', 'style', 'documentation' or 'other'
    [type=literal_error, input_value='robustness', input_type=str]
  ```
- **Impact:** Entire review run crashed (`trace_id: ""`), losing both the trace and the finding.

### Secondary Crash — Missing Gemini `thought_signature` (`Hardonian/Foundry #18`)
- **PR:** https://github.com/Hardonian/Foundry/pull/18 (later fixed in [#20](https://github.com/Hardonian/Foundry/pull/20))
- **Root cause:** On a multi-tool turn over Gemini's OpenAI-compatible endpoint, a serialized `functionCall` entry lacked `extra_content.google.thought_signature` (`position 4`).
- **Error recorded:**
  ```text
  BadRequestError: 400 - Function call is missing a thought_signature in functionCall parts.
  Additional data, function call `default_api:read_repo_file`, position 4.
  ```
- **Impact:** Entire review run crashed (`trace_id: ""`).

### Duplicate Emission Bug (`marshmallow-code/marshmallow #1309`)
- **PR:** https://github.com/marshmallow-code/marshmallow/pull/1309 (later fixed in [#2277](https://github.com/marshmallow-code/marshmallow/pull/2277))
- **Trace ID (Before):** `64d50298d14e4834a64db65e4acb149d` (`run_6a891059daca`)
- **Symptom:** VeriPR emitted the exact same `lru_cache` leak twice (`f-001` and `f-002`, both `src/marshmallow/schema.py:1033`, both `check_label: "turing"`, `faithfulness: 0.7385`), wasting duplicate Turing eval calls.

## 3. General Fixes Applied (Zero Benchmark-Specific Logic)

All fixes live in [`veripr/agent.py`](../veripr/agent.py) with unit tests in [`tests/test_agent_reliability.py`](../tests/test_agent_reliability.py):

1. **Enum normalization (`_normalize_category`, `_normalize_severity`):** Normalizes case/punctuation and maps general synonyms (e.g., `robustness` / `reliability` / `correctness` → `bug`, `moderate` / `warning` → `medium`, unknown categories → `other`, unknown severities → `medium`).
2. **Defensive `submit_finding` handling:** Wraps `Finding(...)` construction in `try/except Exception` so malformed tool args return an error string to the model instead of crashing the run.
3. **Per-run finding deduplication:** Skips duplicate `submit_finding` calls matching an existing candidate's `(path, existing_code.strip(), title.strip().lower())`.
4. **Gemini `thought_signature` preservation & sanitization (`_extract_tool_call_extra_content`, `_sanitize_messages_for_gemini`):** Preserves real signatures verbatim from `extra_content` / `model_extra` and, only when calling a Gemini endpoint (`googleapis.com` or `gemini` model name), attaches Google's documented sentinel `skip_thought_signature_validator` to tool calls that lack one. Non-Gemini requests are left untouched.

## 4. Honest Before vs. After Results (24 Real Public PRs)

| Metric | VeriPR **Before** (`e462f31`) | VeriPR **After** (this commit) | Plain Baseline (Before) | Plain Baseline (After) |
|---|---:|---:|---:|---:|
| **Crash Errors** | **2** | **0** | 0 | 0 |
| **Complete Future AGI Trace Coverage** | **22 / 24** | **24 / 24** | n/a | n/a |
| **Bugs Found (Recall)** | 1 / 24 (4.17%) | 1 / 24 (4.17%) | 2 / 24 (8.33%) | 2 / 24 (8.33%) |
| **Bugs Missed** | 23 | 23 | 22 | 22 |
| **False Alarms** | 1 | 0 | 1 | 2 |
| **Precision** | 50.0% (1/2) | 100.0% (1/1)* | 66.67% (2/3) | 50.0% (2/4) |
| **Hallucinations Quarantined** | 1 | 0 | n/a | n/a |
| **Duplicate Findings Emitted** | 1 (`marshmallow #1309`) | 0 | 0 | 0 |
| **Check Labels (`turing` / `local fallback` / `unverified`)** | 4 / 0 / 0 | 0 / 1 / 0** | n/a | n/a |
| **Total Tokens** | 270,657 | 290,056 | 61,470 | 61,614 |
| **Duration (s)** | 457.6 | 451.4 | — | — |

\* *Sample size caveat:* Precision of `100.0%` after the fix is on `1 / 1` emitted finding — too small to claim general precision superiority over the baseline.

\*\* *Transparent rate-limit disclosure:* During the second consecutive full benchmark run, Future AGI Turing returned HTTP `429` (`window: "day", limit: 1000, reset_at: "2026-12-23T13:43:46.585613+00:00"`). VeriPR did **not** hide or mislabel this: `DataDog/integrations-core #21294`'s recovered finding (`f-001`) was explicitly labelled `check_label: "local fallback"` (`faithfulness: 0.4608`).

### Specific Fixed Cases Verified Live

- **`DataDog/integrations-core #21294`** (`trace_id: 081838a5ea1541f087285648323e518c`, `run_8a42a6ecd86e`):
  - **Before:** Crashed with `ValidationError` (`category='robustness'`).
  - **After:** Completed cleanly and **found the exact real bug** (`clickhouse/datadog_checks/clickhouse/utils.py:30` — *"Unsafe integer casting in parse_version for version strings with non-numeric suffixes"*, `check_label: "local fallback"`, matched fix PR `#24807`). The plain baseline missed this PR in both runs.
- **`Hardonian/Foundry #18`** (`trace_id: 9e1485c820784a95a15b5f97160cd612`, `run_9cbec9b8da49`):
  - **Before:** Crashed with HTTP `400` missing `thought_signature` at position 4.
  - **After:** Completed cleanly with zero API errors (emitted 0 findings; missed the redaction bug like the baseline).
- **`marshmallow-code/marshmallow #1309`** (`trace_id: 1c1b682f3c394d0bbede6c8536dc0543`, `run_72772afc533d`):
  - **Before:** Found the real `lru_cache` leak twice identically (`f-001` & `f-002`).
  - **After:** Zero duplicates, though `gemini-3.5-flash-lite` did not emit the finding on the second run (model variance across stochastic runs).

## 5. Honest Takeaway & Remaining Limitations

1. **Reliability improved cleanly:** Eliminating the two crashes moved trace completion from `22 / 24` to `24 / 24` and recovered the real `parse_version` crash bug on `DataDog/integrations-core #21294`.
2. **Recall on isolated real-world OSS diffs is low for both systems:** Both VeriPR (`4.17%`) and the plain single-prompt baseline (`8.33%`) miss most subtle multi-file regressions (e.g., IPv6 zone-ID parsing, Newton line search, DST rounding, generator exhaustion) when running `gemini-3.5-flash-lite` on isolated PR diffs without full test execution or repo-wide dependency history.
3. **Token cost:** VeriPR's tool-calling loop used ~`4.7x` more tokens (`290k` vs `61k`) than a single-prompt baseline.
