from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

_ROOT = Path(__file__).resolve().parent.parent
_DATASET = _ROOT / "benchmarks" / "real_public_prs.json"
_FIX_DIFFS_DIR = _ROOT / "benchmarks" / "real_public_prs_fix_diffs"

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")


def _fetch_fix_diff(repo: str, fix_pr_number: int) -> str:
    try:
        proc = subprocess.run(
            ["gh", "pr", "diff", str(fix_pr_number), "--repo", repo],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout
    except FileNotFoundError:
        pass
    resp = httpx.get(
        f"https://github.com/{repo}/pull/{fix_pr_number}.diff",
        headers={"User-Agent": "VeriPR-Benchmark-Validator/0.1"},
        follow_redirects=True,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.text


_FIXTURE_DIRS = {"data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots"}


def _is_test_path(path: str) -> bool:
    p = path.lower().replace("\\", "/")
    parts = set(p.split("/"))
    if parts & _FIXTURE_DIRS:
        return False
    name = p.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{p}"
        or "/test/" in f"/{p}"
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _is_fixture_path(path: str) -> bool:
    parts = {seg.lower() for seg in path.replace("\\", "/").split("/")}
    return bool(parts & _FIXTURE_DIRS)


def _extract_fix_ground_truth(raw_diff: str) -> dict[str, Any]:
    changed_files: list[str] = []
    test_files: list[str] = []
    fixture_files: list[str] = []
    functions: set[str] = set()
    line_ranges: dict[str, list[list[int]]] = {}

    current_path = ""
    for line in raw_diff.splitlines():
        if line.startswith("+++ b/"):
            current_path = line[6:].strip()
            if _is_fixture_path(current_path):
                if current_path not in fixture_files:
                    fixture_files.append(current_path)
            elif _is_test_path(current_path):
                if current_path not in test_files:
                    test_files.append(current_path)
            else:
                if current_path not in changed_files:
                    changed_files.append(current_path)
            continue
        if line.startswith("+++ /dev/null"):
            current_path = ""
            continue
        m = _HUNK_RE.match(line)
        if m and current_path:
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            header_ctx = (m.group(5) or "").strip()
            if not _is_test_path(current_path) and not _is_fixture_path(current_path):
                old_end = old_start + max(0, old_count - 1)
                line_ranges.setdefault(current_path, []).append([old_start, old_end])
                if dm := _DEF_RE.match(header_ctx):
                    functions.add(dm.group(1))
            continue
        if (
            current_path
            and not _is_test_path(current_path)
            and not _is_fixture_path(current_path)
            and line.startswith(("+", "-"))
            and not line.startswith(("+++", "---"))
        ):
            if dm := _DEF_RE.match(line[1:]):
                functions.add(dm.group(1))

    return {
        "fix_changed_files": changed_files,
        "fix_changed_functions": sorted(functions),
        "fix_changed_line_ranges": line_ranges,
        "fix_test_files": test_files,
        "fix_fixture_files_excluded": fixture_files,
    }


def main() -> int:
    _FIX_DIFFS_DIR.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = json.loads(_DATASET.read_text(encoding="utf-8"))
    validated = 0
    errors: list[str] = []

    for idx, case in enumerate(cases, start=1):
        cid = case["id"]
        repo = case["repo"]
        fix_num = int(case["fix_pr_number"])
        out_path = _FIX_DIFFS_DIR / f"{cid}.fix.diff"
        try:
            if out_path.is_file() and out_path.stat().st_size > 0:
                raw_diff = out_path.read_text(encoding="utf-8", errors="replace")
            else:
                raw_diff = _fetch_fix_diff(repo, fix_num)
                out_path.write_text(raw_diff, encoding="utf-8")
            extracted = _extract_fix_ground_truth(raw_diff)
            case["fix_diff_file"] = f"benchmarks/real_public_prs_fix_diffs/{cid}.fix.diff"
            case["fix_diff_bytes"] = len(raw_diff.encode("utf-8"))
            case.update(extracted)
            case["auto_extracted_fix_metadata"] = {
                "method": "fix_pr_diff_hunk_extraction",
                "source_diff": case["fix_diff_file"],
                "validated": bool(extracted["fix_changed_files"]),
            }
            case.setdefault("adjudication_status", "unadjudicated")
            case.setdefault("adjudicated_bug_label", None)
            case["ground_truth_validated"] = bool(extracted["fix_changed_files"])
            case["validation_method"] = "fix_pr_diff_hunk_extraction"
            if case["ground_truth_validated"]:
                validated += 1
            print(
                f"[{idx}/{len(cases)}] {repo} fix#{fix_num}: "
                f"src={len(extracted['fix_changed_files'])} fn={len(extracted['fix_changed_functions'])} "
                f"tests={len(extracted['fix_test_files'])}",
                flush=True,
            )
        except Exception as exc:
            err = f"{cid}: {type(exc).__name__}: {exc}"
            errors.append(err)
            case["ground_truth_validated"] = False
            print(f"[{idx}/{len(cases)}] ERROR {err}", file=sys.stderr, flush=True)

    _DATASET.write_text(json.dumps(cases, indent=2), encoding="utf-8")
    print(f"Validated {validated}/{len(cases)} fix PR diffs. Errors: {len(errors)}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
