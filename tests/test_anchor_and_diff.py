from __future__ import annotations

import subprocess
from pathlib import Path

from veripr.anchor import (
    anchor_or_relocate,
    build_unified_patch,
    compute_line_diff,
    resolve_comment_in_file,
    validate_patch_with_git,
)
from veripr.diff_parser import load_git_diff, parse_unified_diff


def test_parse_and_anchor_new_and_old_sides() -> None:
    raw = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,3 +1,4 @@\n"
        " def greet(name):\n"
        "-    return 'hi ' + name\n"
        "+    msg = f'hello {name}'\n"
        "+    return msg\n"
    )
    files = parse_unified_diff(raw)
    assert len(files) == 1
    df = files[0]

    new_res = resolve_comment_in_file("    msg = f'hello {name}'\n    return msg", df)
    assert new_res.anchored is True
    assert new_res.anchor_side == "new_hunk"
    assert (new_res.start_line, new_res.end_line) == (2, 3)

    old_res = resolve_comment_in_file("    return 'hi ' + name", df)
    assert old_res.anchored is True
    assert old_res.anchor_side == "old_hunk"
    assert old_res.start_line == 2


def test_cross_file_unique_relocation_and_ambiguity_refusal() -> None:
    raw = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def alpha():\n"
        "+    x = unsafe_call()\n"
        "     return 1\n"
        "diff --git a/b.py b/b.py\n"
        "--- a/b.py\n"
        "+++ b/b.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def beta():\n"
        "+    shared_line()\n"
        "     return 2\n"
        "diff --git a/c.py b/c.py\n"
        "--- a/c.py\n"
        "+++ b/c.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def gamma():\n"
        "+    shared_line()\n"
        "     return 3\n"
    )
    files = parse_unified_diff(raw)
    moved = anchor_or_relocate("    x = unsafe_call()", "b.py", files)
    assert moved.anchored is True
    assert moved.relocated is True
    assert moved.resolved_path == "a.py"
    assert moved.start_line == 2

    ambiguous = anchor_or_relocate("    shared_line()", "a.py", files)
    assert ambiguous.anchored is False
    assert "ambiguous" in ambiguous.reason


def test_git_diff_and_patch_validation(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(tmp_path), check=True)

    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "calc.py"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True, capture_output=True)

    target.write_text("def add(a, b):\n    res = a - b\n    return res\n", encoding="utf-8")
    files, label = load_git_diff(tmp_path, mode="workspace")
    assert "workspace" in label
    assert len(files) == 1

    res = anchor_or_relocate("    res = a - b", "calc.py", files)
    assert res.anchored is True
    patch = build_unified_patch(files[0], res.start_line, res.end_line, "    res = a + b")
    ok, msg = validate_patch_with_git(tmp_path, patch)
    assert ok is True, msg

    lcs = compute_line_diff("    res = a - b", "    res = a + b")
    assert any(item["type"] == "added" for item in lcs)
