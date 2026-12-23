<div align="center">

<img src="docs/assets/veripr-logo.svg" alt="VeriPR Logo" width="340" />

### Grounded PR Review & Docker-Sandboxed Patch Agent

[![VeriPR CI](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml/badge.svg)](https://github.com/Aryanxp1/veripr/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Future AGI](https://img.shields.io/badge/Future%20AGI-TraceAI%20%2B%20Turing%20Evals-2BDE5E)](docs/future-agi-trace-study.md)
[![Docker Sandbox](https://img.shields.io/badge/Sandbox-Docker%20--network%3Dnone-2496ED?logo=docker&logoColor=white)](veripr/sandbox.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

**Future AGI Hacks — Track 02 (Engineering at Enterprise Scale)** · Author: [Aryan Vishwakarma](https://github.com/Aryanxp1)

</div>

---

## Problem

AI PR reviewers frequently waste engineer time by hallucinating line numbers or nonexistent APIs, ignoring team rules, proposing untested patches, and silently claiming checks passed when evaluators or test runners were unavailable.

**VeriPR** grounds every finding in immutable tool observations and verbatim diff quotes, labels every finding's check honestly as **`turing`**, **`local fallback`**, or **`unverified`**, runs candidate patch tests strictly inside a **secret-free, `--network=none` Docker container**, and requires explicit human approval before applying patches or posting to GitHub.

## Demo

- **Local Studio:** run `veripr serve` and open `http://127.0.0.1:8787/studio` (benchmark view at `/benchmark`, TrajectDB Observatory at `/observatory`).
- **One-click Cloud Blueprint:** deploy [`render.yaml`](render.yaml) on Render (public deploys automatically disable patch execution with HTTP `403`, `sandbox_mode: "disabled_public"`).

## Quick Start (3 Commands)

```bash
git clone https://github.com/Aryanxp1/veripr.git && cd veripr && python -m venv .venv && pip install -e ".[dev]"
veripr config set --preset gemini VERIPR_API_KEY=<your_key> FI_API_KEY=<fi_key> FI_SECRET_KEY=<fi_secret>
veripr review --repo . --mode auto   # or: veripr serve
```

---

## Architecture

<p align="center">
  <img src="docs/assets/veripr-architecture.svg" alt="VeriPR Grounded Verification Architecture" width="100%" />
</p>

### 4-Layer Anti-Hallucination & Verification Pipeline

1. **Observation Ledger (`[[obs-xxxxxx]]`):** Every `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, and `inspect_python_symbols` call mints an immutable observation ID. Findings or summaries missing valid citations are blocked (`quarantined_citation`).
2. **Deterministic Quote Anchoring:** Models never guess line numbers. Quoted `existing_code` is matched verbatim across added diff lines, full files, deleted old-side hunks, and unique cross-file locations before quarantining unlocatable claims (`quarantined_ungrounded`).
3. **Future AGI Evals with Explicit Check Labels:** Runs `groundedness` and `is_factually_consistent` on Future AGI `turing_flash` alongside backticked-symbol and omission-contradiction guards (`quarantined_eval`). Every finding carries an explicit label across CLI, HTML, SARIF, and Studio UI:
   - **`turing`** — scored by live Future AGI Turing cloud evaluation.
   - **`local fallback`** — scored by local heuristics (missing keys or Turing HTTP `429` rate limit).
   - **`unverified`** — evaluator errored or unavailable (fails closed: `passed=False`).
4. **Diff-Proof Fact-Checker & Docker-Only Sandbox:** Conservative diff-proof filtering (`quarantined_fact_check`), followed by patch testing strictly inside Docker (`--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true --pids-limit=128 --memory=512m --cpus=1`) against a secret-free staged copy (stripping `.git`, `.env`, `*.pem`, keys). If Docker is unavailable, VeriPR does **not** run tests on the host — it marks the patch **`unverified`**. Execution is disabled on public deploys (`RENDER` / `VERIPR_DISABLE_SANDBOX_EXEC=1`).

> Optional trajectory layer (**TrajectDB** OTLP, SQL/ATQL, Observatory, and counterfactual branching) lives in [`docs/trajectdb.md`](docs/trajectdb.md) without modifying SQLite persistence or removing any code.

---

## Real 24 Public PR Benchmark (Head-to-Head vs. Plain Baseline)

We evaluated the full **VeriPR agent** and a **plain single-prompt baseline** on the exact same model (`gemini-3.5-flash-lite`) across **24 real merged public GitHub PRs** with verified later fix PRs as proof ([`benchmarks/real_public_prs.json`](benchmarks/real_public_prs.json), [`benchmarks/public_pr_results.json`](benchmarks/public_pr_results.json)).

Each PR has one labelled bug proven by its later fix PR. Extra findings not matching the labelled target file + fix keywords count as `false_alarms` identically for both systems.

| System (`gemini-3.5-flash-lite`) | Bugs Found | Bugs Missed | False Alarms | Crash Errors | Check Labels | Tokens |
|---|---:|---:|---:|---:|---|---:|
| **VeriPR Full Agent (Before Fix · `e462f31`)** | 1 / 24 (`4.17%`) | 23 | 1 | **2** | `4 turing` | 270,657 |
| **VeriPR Full Agent (After Fix · `3a5145a`)** | 1 / 24 (`4.17%`) | 23 | 0 | **0** | `1 local fallback`* | 290,056 |
| **Plain Single-Prompt Baseline (Before)** | 2 / 24 (`8.33%`) | 22 | 1 | 0 | n/a | 61,470 |
| **Plain Single-Prompt Baseline (After)** | 2 / 24 (`8.33%`) | 22 | 2 | 0 | n/a | 61,614 |

\* *During the second consecutive full run, Future AGI Turing returned HTTP `429` (`window: day, limit: 1000`); VeriPR transparently labelled the recovered `DataDog/integrations-core #21294` finding as `local fallback` instead of claiming `turing`.*

**Honest takeaway:** On isolated diffs of subtle multi-file OSS regressions (e.g., IPv6 zone IDs, Newton line search, DST beat rounding), **both** VeriPR (`4.17%`) and the plain baseline (`8.33%`) have low recall with `gemini-3.5-flash-lite`, and VeriPR uses ~`4.7x` more tokens. Where VeriPR added concrete value was eliminating crashes (`2 → 0`), suppressing unverified claims, and recovering the real `parse_version` crash bug on `DataDog/integrations-core #21294` (missed by the baseline in both runs).

---

## Future AGI Trace-Driven Fix (Before / After)

Full details with exact Future AGI trace IDs live in [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md):

1. **Failure found in trace (`e462f31`):** `DataDog/integrations-core #21294` crashed with an unhandled Pydantic `ValidationError` (`category='robustness'`); `Hardonian/Foundry #18` crashed with Gemini HTTP `400` missing `thought_signature` at position 4; `marshmallow #1309` emitted the real `lru_cache` finding twice (`f-001` & `f-002`).
2. **General fix (`veripr/agent.py`, zero benchmark-specific checks):** Added `_normalize_category` / `_normalize_severity`, defensive `Finding(...)` error handling, per-run duplicate finding deduplication, and Gemini `thought_signature` preservation/sanitization (`tests/test_agent_reliability.py`).
3. **Result:** Crash errors dropped **`2 → 0`**, Future AGI trace coverage rose **`22/24 → 24/24`**, duplicate emissions dropped **`1 → 0`**, and `DataDog/integrations-core #21294` recovered to find the real bug (`clickhouse/datadog_checks/clickhouse/utils.py:30`, proved by fix PR `#24807`).

---

## Synthetic Gate & E2E Tests (Separate From Real Public PRs)

These smaller synthetic suites verify internal gate mechanics and should **not** be confused with real-world OSS recall:

- **24-Candidate Gate Ablation** (`veripr eval`, [`benchmarks/pr_eval_dataset.json`](benchmarks/pr_eval_dataset.json)): Tests whether Layers 1–4 block 12 fabricated/contradicted traps while keeping 12 grounded bugs (`12/12` kept, `0/12` leaked).
- **6-PR Synthetic E2E** (`veripr eval --e2e`, [`benchmarks/e2e_pr_cases.json`](benchmarks/e2e_pr_cases.json)): 4 small planted-bug repos + 2 clean controls (`100%` precision, `0/2` clean-PR FPs, `75%` strict atomic recall — `6/8` due to 2 merged finding pairs).

## Verification & Tests

```bash
# Run full test suite (set VERIPR_REQUIRE_LIVE_TRAJECTDB=1 to require real trajectdb binary tests)
pytest tests -v -rs

# Reproduce the 24 real public PR head-to-head benchmark
veripr eval --public-prs --save-report
```

## Documentation

- **Future AGI trace study (before/after):** [`docs/future-agi-trace-study.md`](docs/future-agi-trace-study.md)
- **TrajectDB & Observatory guide:** [`docs/trajectdb.md`](docs/trajectdb.md)
- **Full CLI, providers, Render deploy & screenshots:** [`docs/extras.md`](docs/extras.md)
- **Engineering & handoff context:** [`CONTEXT.md`](CONTEXT.md)
- **GitHub Actions SARIF example:** [`docs/examples/github-action-veripr-pr.yml`](docs/examples/github-action-veripr-pr.yml)

Licensed under the [MIT License](LICENSE) — Copyright (c) 2026 Aryan Vishwakarma.
