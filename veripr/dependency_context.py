from __future__ import annotations

import ast
import subprocess
from pathlib import Path

from .diff_parser import is_sensitive_repo_path
from .models import DiffFile

_IGNORED_CALL_NAMES = frozenset({
    "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple", "range",
    "enumerate", "zip", "min", "max", "sum", "any", "all", "sorted", "reversed",
    "isinstance", "issubclass", "getattr", "setattr", "hasattr", "print", "type",
    "super", "repr", "abs", "round", "open", "next", "iter", "map", "filter",
    "Exception", "ValueError", "TypeError", "KeyError", "RuntimeError",
})
_FIXTURE_SEGMENTS = frozenset({"data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots", "node_modules", ".git"})


def _changed_new_lines(df: DiffFile) -> set[int]:
    lines: set[int] = set()
    for hunk in df.hunks:
        for dl in hunk.lines:
            if dl.kind in ("added", "deleted") and dl.new_line is not None:
                lines.add(dl.new_line)
        if hunk.new_count == 0 and hunk.new_start > 0:
            lines.add(hunk.new_start)
    return lines


def _extract_callees(node: ast.AST) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            name = ""
            if isinstance(child.func, ast.Name):
                name = child.func.id
            elif isinstance(child.func, ast.Attribute):
                name = child.func.attr
            if name and name not in _IGNORED_CALL_NAMES and len(name) >= 2 and name not in seen:
                seen.add(name)
                out.append(name)
    return out[:12]


def _find_grep_references(repo_dir: Path, symbol: str, *, exclude_path: str = "", max_hits: int = 8) -> tuple[list[str], list[str]]:
    if not symbol or len(symbol) < 3 or len(symbol) > 80:
        return [], []
    if not (repo_dir / ".git").exists():
        return [], []
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "grep", "-n", "-F", "-w", "--max-count=6", "-e", symbol, "--", "*.py"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=8,
        check=False,
    )
    if proc.returncode not in (0, 1):
        return [], []
    callers: list[str] = []
    tests: list[str] = []
    norm_exclude = exclude_path.replace("\\", "/").lstrip("/")
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        rel = line.split(":", 1)[0].replace("\\", "/")
        if is_sensitive_repo_path(rel):
            continue
        segs = {s.lower() for s in rel.split("/")}
        if segs & _FIXTURE_SEGMENTS:
            continue
        if rel == norm_exclude:
            continue
        fname = Path(rel).name.lower()
        is_test = fname.startswith("test_") or fname.endswith("_test.py") or "tests" in segs or "test" in segs
        entry = line[:160]
        if is_test:
            if len(tests) < 6 and rel not in tests:
                tests.append(rel)
        elif len(callers) < max_hits:
            callers.append(entry)
    return callers, tests


def trace_symbol_impact_detail(repo_dir: Path, rel_path: str, symbol: str) -> dict[str, object]:
    """Trace AST definition, direct callees, repo-wide callers, and related test files for a Python symbol."""
    clean_rel = rel_path.replace("\\", "/").lstrip("/")
    target = (repo_dir / clean_rel).resolve()
    callees: list[str] = []
    def_range = ""
    if target.is_file() and target.suffix == ".py" and not is_sensitive_repo_path(clean_rel):
        try:
            src = target.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
                    end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                    def_range = f"{clean_rel}:{node.lineno}-{end_ln}"
                    callees = _extract_callees(node)
                    break
        except Exception:
            pass
    callers, test_files = _find_grep_references(repo_dir, symbol, exclude_path=clean_rel, max_hits=10)
    return {
        "path": clean_rel,
        "symbol": symbol,
        "definition": def_range,
        "callees": callees,
        "callers": callers,
        "related_tests": test_files,
    }


def extract_changed_symbol_impact(
    repo_dir: Path,
    diff_files: list[DiffFile],
    *,
    max_symbols: int = 8,
    max_chars: int = 3200,
) -> str:
    """Build a compact AST + caller/callee + related-test dependency map for changed Python symbols."""
    sections: list[str] = []
    total_len = 0
    seen_symbols: set[tuple[str, str]] = set()
    for df in diff_files:
        if df.is_binary:
            continue
        rel = df.display_path.replace("\\", "/").lstrip("/")
        if not rel.endswith(".py") or is_sensitive_repo_path(rel):
            continue
        src = df.new_content
        if not src:
            candidate = (repo_dir / rel).resolve()
            if candidate.is_file():
                try:
                    src = candidate.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    src = ""
        if not src:
            continue
        changed_lines = _changed_new_lines(df)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        matched_nodes: list[tuple[int, str, ast.AST]] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                end_ln = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
                if not changed_lines or any(node.lineno <= ln <= end_ln for ln in changed_lines):
                    matched_nodes.append((node.lineno, node.name, node))
        # Prefer innermost functions/methods before outer classes
        matched_nodes.sort(key=lambda item: (isinstance(item[2], ast.ClassDef), item[0]))
        for lineno, name, node in matched_nodes:
            if len(seen_symbols) >= max_symbols:
                break
            if (rel, name) in seen_symbols or name in {"__init__"} and len(matched_nodes) > 3:
                continue
            seen_symbols.add((rel, name))
            end_ln = int(getattr(node, "end_lineno", lineno) or lineno)
            callees = _extract_callees(node)
            callers, tests = _find_grep_references(repo_dir, name, exclude_path=rel, max_hits=4)
            lines = [f"- `{rel}:{lineno}-{end_ln}` `{name}`"]
            if callees:
                lines.append(f"  callees: {', '.join(f'`{c}`' for c in callees[:8])}")
            if callers:
                caller_refs = [c.split(":", 2)[:2] for c in callers[:4]]
                formatted = ", ".join(f"`{item[0]}:{item[1]}`" for item in caller_refs if len(item) == 2)
                if formatted:
                    lines.append(f"  callers: {formatted}")
            if tests:
                lines.append(f"  tests: {', '.join(f'`{t}`' for t in tests[:4])}")
            block = "\n".join(lines)
            if total_len + len(block) + 1 > max_chars:
                break
            sections.append(block)
            total_len += len(block) + 1
        if len(seen_symbols) >= max_symbols or total_len >= max_chars:
            break
    return "\n".join(sections)
