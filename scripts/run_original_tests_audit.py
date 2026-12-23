from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from veripr.benchmark import _checkout_repo_at_commit, _run_original_repo_tests_in_docker

_ROOT = Path(__file__).resolve().parent.parent
_DATASET = _ROOT / "benchmarks" / "real_public_prs.json"
_OUT = _ROOT / "benchmarks" / "original_tests_results.json"


def main() -> int:
    cases: list[dict[str, Any]] = json.loads(_DATASET.read_text(encoding="utf-8"))
    cache_dir = Path.home() / ".veripr" / "bench_repos"
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr-orig-tests-"))
    worktrees: list[tuple[Path, Path]] = []
    results: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    try:
        for idx, case in enumerate(cases, start=1):
            repo_dir = tmp_root / case["id"]
            ok_co, co_note = _checkout_repo_at_commit(
                str(case["repo"]),
                str(case["bug_commit_sha"]),
                int(case["bug_pr_number"]),
                cache_dir,
                repo_dir,
            )
            if not ok_co:
                entry = {
                    "id": case["id"],
                    "repo": case["repo"],
                    "status": "skipped_checkout_failed",
                    "tests": [],
                    "image": "",
                    "detail": co_note,
                }
            else:
                worktrees.append((cache_dir / f"{str(case['repo']).replace('/', '__')}.git", repo_dir))
                test_res = _run_original_repo_tests_in_docker(
                    repo_dir,
                    list(case.get("fix_test_files") or []),
                    repo_slug=str(case["repo"]),
                    timeout_s=45,
                )
                entry = {
                    "id": case["id"],
                    "repo": case["repo"],
                    "commit": co_note,
                    **test_res,
                }
            status = str(entry["status"])
            counts[status] = counts.get(status, 0) + 1
            results.append(entry)
            print(f"[{idx}/{len(cases)}] {case['id']:45s} -> {status} ({entry.get('image') or 'none'})", flush=True)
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
        "network_mode": "none",
        "cases_total": len(results),
        "summary_counts": counts,
        "results": results,
    }
    _OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Summary: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
