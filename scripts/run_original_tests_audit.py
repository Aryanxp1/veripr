from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from veripr.benchmark import _checkout_repo_at_commit, _run_paired_repo_tests_in_docker

_ROOT = Path(__file__).resolve().parent.parent
_DATASET = _ROOT / "benchmarks" / "real_public_prs.json"
_OUT = _ROOT / "benchmarks" / "original_tests_results.json"


def main() -> int:
    cases: list[dict[str, Any]] = json.loads(_DATASET.read_text(encoding="utf-8"))
    cache_dir = Path.home() / ".veripr" / "bench_repos"
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr-paired-tests-"))
    worktrees: list[tuple[Path, Path]] = []
    results: list[dict[str, Any]] = []
    transition_counts: dict[str, int] = {}
    buggy_counts: dict[str, int] = {}
    fixed_counts: dict[str, int] = {}

    try:
        for idx, case in enumerate(cases, start=1):
            bare_dir = cache_dir / f"{str(case['repo']).replace('/', '__')}.git"
            bug_dir = tmp_root / f"{case['id']}__bug"
            fix_dir = tmp_root / f"{case['id']}__fix"
            fix_diff_path = _ROOT / str(case.get("fix_diff_file") or "")
            fix_diff_text = (
                fix_diff_path.read_text(encoding="utf-8", errors="replace")
                if fix_diff_path.is_file()
                else ""
            )

            ok_bug, bug_note = _checkout_repo_at_commit(
                str(case["repo"]),
                str(case["bug_commit_sha"]),
                int(case["bug_pr_number"]),
                cache_dir,
                bug_dir,
            )
            if ok_bug:
                worktrees.append((bare_dir, bug_dir))

            ok_fix, fix_note = _checkout_repo_at_commit(
                str(case["repo"]),
                str(case.get("fix_commit_sha") or ""),
                int(case.get("fix_pr_number") or 0),
                cache_dir,
                fix_dir,
            )
            if ok_fix:
                worktrees.append((bare_dir, fix_dir))

            if not ok_bug or not ok_fix:
                reason = f"bug={bug_note}; fix={fix_note}"
                entry: dict[str, Any] = {
                    "id": case["id"],
                    "repo": case["repo"],
                    "bug_commit": bug_note if ok_bug else "",
                    "fix_commit": fix_note if ok_fix else "",
                    "transition": "skipped_checkout_failed",
                    "tests": [],
                    "selected_test_functions": [],
                    "image": "",
                    "command": "",
                    "test_injection_method": "none",
                    "buggy_result": {"status": "skipped_checkout_failed", "detail": reason},
                    "fixed_result": {"status": "skipped_checkout_failed", "detail": reason},
                }
            else:
                paired = _run_paired_repo_tests_in_docker(
                    bug_dir,
                    fix_dir,
                    list(case.get("fix_test_files") or []),
                    fix_diff_text,
                    repo_slug=str(case["repo"]),
                    timeout_s=60,
                )
                entry = {
                    "id": case["id"],
                    "repo": case["repo"],
                    "bug_commit": bug_note,
                    "fix_commit": fix_note,
                    **paired,
                }

            tr = str(entry["transition"])
            bs = str(entry["buggy_result"]["status"])
            fs = str(entry["fixed_result"]["status"])
            transition_counts[tr] = transition_counts.get(tr, 0) + 1
            buggy_counts[bs] = buggy_counts.get(bs, 0) + 1
            fixed_counts[fs] = fixed_counts.get(fs, 0) + 1
            results.append(entry)
            print(
                f"[{idx}/{len(cases)}] {case['id']:45s} -> {tr:24s} "
                f"(bug={bs}, fix={fs}, img={entry.get('image') or 'none'})",
                flush=True,
            )
    finally:
        for bare_dir, wt_dir in worktrees:
            subprocess.run(
                ["git", "--git-dir", str(bare_dir), "worktree", "remove", "--force", str(wt_dir)],
                capture_output=True,
                timeout=20,
                check=False,
            )
        shutil.rmtree(tmp_root, ignore_errors=True)

    payload = {
        "execution_mode": "paired_buggy_vs_fixed",
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "network_mode": "none",
        "cases_total": len(results),
        "transition_counts": transition_counts,
        "summary_counts": transition_counts,
        "buggy_summary_counts": buggy_counts,
        "fixed_summary_counts": fixed_counts,
        "results": results,
    }
    _OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Transitions: {transition_counts}")
    print(f"Buggy: {buggy_counts}")
    print(f"Fixed: {fixed_counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
