from __future__ import annotations

import ast
import re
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
    "if", "for", "while", "switch", "return", "catch", "function", "match", "loop",
})
_FIXTURE_SEGMENTS = frozenset({
    "data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots", "node_modules", ".git",
})

_JS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_JS_DEF_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:function\s+([A-Za-z_$][A-Za-z0-9_$]*)"
    r"|class\s+([A-Za-z_$][A-Za-z0-9_$]*)"
    r"|(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>)"
)
_GO_DEF_RE = re.compile(
    r"^\s*(?:func\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(|type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b)"
)
_RS_DEF_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?"
    r"(?:fn\s+([A-Za-z_][A-Za-z0-9_]*)|struct\s+([A-Za-z_][A-Za-z0-9_]*)|enum\s+([A-Za-z_][A-Za-z0-9_]*)|trait\s+([A-Za-z_][A-Za-z0-9_]*))"
)
_GENERIC_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s*\(")

_RISK_DELETED_GUARD_RE = re.compile(
    r"^\s*(?:except\b|catch\b|if\b|assert\b|require\b|unless\b)",
)
_RISK_CONCURRENCY_OR_CACHE_RE = re.compile(
    r"\b(?:lru_cache|functools\.cache|@cache\b|ProcessPoolExecutor|ThreadPoolExecutor|threading\.Lock|asyncio\.Lock|sync\.Mutex|RwLock|Arc<Mutex)\b"
)


def _changed_new_lines(df: DiffFile) -> set[int]:
    lines: set[int] = set()
    for hunk in df.hunks:
        cursor = hunk.new_start
        for dl in hunk.lines:
            if dl.new_line is not None:
                cursor = dl.new_line
            if dl.kind == "added" and dl.new_line is not None:
                lines.add(dl.new_line)
            elif dl.kind == "deleted":
                anchor = dl.new_line if dl.new_line is not None else cursor
                if anchor > 0:
                    lines.add(anchor)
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


def _extract_regex_callees(lines: list[str], start_idx: int, end_idx: int, self_name: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for line in lines[start_idx:end_idx]:
        for match in _GENERIC_CALL_RE.finditer(line):
            name = match.group(1)
            if name == self_name or name in _IGNORED_CALL_NAMES or name in seen:
                continue
            seen.add(name)
            out.append(name)
            if len(out) >= 12:
                return out
    return out


def _language_pathspecs(rel_path: str) -> tuple[str, ...]:
    suffix = Path(rel_path).suffix.lower()
    if suffix == ".py":
        return ("*.py",)
    if suffix in _JS_EXTS:
        return ("*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs")
    if suffix == ".go":
        return ("*.go",)
    if suffix == ".rs":
        return ("*.rs",)
    return ("*.py",)


def _is_test_path(rel_posix: str) -> bool:
    norm = rel_posix.replace("\\", "/").lower()
    segs = set(norm.split("/"))
    fname = Path(norm).name
    if fname.startswith("test_") or fname.endswith("_test.py") or fname.endswith("_test.go"):
        return True
    if ".test." in fname or ".spec." in fname:
        return True
    if "tests" in segs or "test" in segs or "__tests__" in segs:
        return True
    return False


def _find_grep_references(
    repo_dir: Path,
    symbol: str,
    *,
    exclude_path: str = "",
    max_hits: int = 8,
    pathspecs: tuple[str, ...] = ("*.py",),
) -> tuple[list[str], list[str]]:
    if not symbol or len(symbol) < 3 or len(symbol) > 80:
        return [], []
    if not (repo_dir / ".git").exists():
        return [], []
    cmd = ["git", "-c", "core.quotepath=false", "grep", "-n", "-F", "-w", "--max-count=6", "-e", symbol]
    if pathspecs:
        cmd.extend(["--", *pathspecs])
    proc = subprocess.run(
        cmd,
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
        entry = line[:160]
        if _is_test_path(rel):
            if len(tests) < 6 and rel not in tests:
                tests.append(rel)
        elif len(callers) < max_hits:
            callers.append(entry)
    return callers, tests


def _extract_brace_symbols(src: str, suffix: str) -> list[tuple[int, int, str, list[str]]]:
    """Extract (start_line, end_line, name, callees) for JS/TS, Go, and Rust files."""
    if suffix in _JS_EXTS:
        pattern = _JS_DEF_RE
    elif suffix == ".go":
        pattern = _GO_DEF_RE
    elif suffix == ".rs":
        pattern = _RS_DEF_RE
    else:
        return []

    lines = src.splitlines()
    symbols: list[tuple[int, int, str, list[str]]] = []
    for idx, line in enumerate(lines):
        m = pattern.match(line)
        if not m:
            continue
        name = next((g for g in m.groups() if g), "")
        if not name:
            continue
        start_ln = idx + 1
        end_ln = start_ln
        depth = 0
        opened = False
        limit = min(len(lines), idx + 160)
        for scan in range(idx, limit):
            text = lines[scan]
            if "{" in text:
                depth += text.count("{")
                opened = True
            if "}" in text:
                depth -= text.count("}")
            end_ln = scan + 1
            if opened and depth <= 0:
                break
        callees = _extract_regex_callees(lines, idx, end_ln, name)
        symbols.append((start_ln, end_ln, name, callees))
    return symbols


def _extract_diff_risk_signals(diff_files: list[DiffFile], *, max_signals: int = 6) -> list[str]:
    """Highlight structural risk patterns in non-test production hunks (general heuristics)."""
    signals: list[str] = []
    seen: set[str] = set()
    for df in diff_files:
        if df.is_binary:
            continue
        rel = df.display_path.replace("\\", "/").lstrip("/")
        if is_sensitive_repo_path(rel) or _is_test_path(rel):
            continue
        for hunk in df.hunks:
            for dl in hunk.lines:
                if len(signals) >= max_signals:
                    return signals
                text = dl.content.strip()
                if not text or text.startswith(("#", "//", "/*", "*")):
                    continue
                if dl.kind == "deleted" and _RISK_DELETED_GUARD_RE.match(text):
                    ln = dl.old_line or hunk.old_start
                    item = f"- deleted guard/handler at `{rel}:{ln}`: `{text[:96]}`"
                    if item not in seen:
                        seen.add(item)
                        signals.append(item)
                elif dl.kind in ("added", "deleted"):
                    hit = _RISK_CONCURRENCY_OR_CACHE_RE.search(text)
                    if hit:
                        ln = dl.new_line if dl.new_line is not None else (dl.old_line or hunk.new_start)
                        verb = "added" if dl.kind == "added" else "removed"
                        item = f"- {verb} `{hit.group(0)}` at `{rel}:{ln}`: `{text[:96]}`"
                        if item not in seen:
                            seen.add(item)
                            signals.append(item)
    return signals


def trace_symbol_impact_detail(repo_dir: Path, rel_path: str, symbol: str) -> dict[str, object]:
    """Trace definition, direct callees, repo-wide callers, and related test files (Python, JS/TS, Go, Rust)."""
    clean_rel = rel_path.replace("\\", "/").lstrip("/")
    target = (repo_dir / clean_rel).resolve()
    suffix = target.suffix.lower()
    callees: list[str] = []
    def_range = ""
    if target.is_file() and not is_sensitive_repo_path(clean_rel):
        try:
            src = target.read_text(encoding="utf-8", errors="replace")
            if suffix == ".py":
                tree = ast.parse(src)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
                        end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                        def_range = f"{clean_rel}:{node.lineno}-{end_ln}"
                        callees = _extract_callees(node)
                        break
            elif suffix in _JS_EXTS or suffix in {".go", ".rs"}:
                for start_ln, end_ln, name, sym_callees in _extract_brace_symbols(src, suffix):
                    if name == symbol:
                        def_range = f"{clean_rel}:{start_ln}-{end_ln}"
                        callees = sym_callees
                        break
        except Exception:
            pass
    callers, test_files = _find_grep_references(
        repo_dir,
        symbol,
        exclude_path=clean_rel,
        max_hits=10,
        pathspecs=_language_pathspecs(clean_rel),
    )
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
    """Build a compact AST/symbol + caller/callee + related-test + risk-signal map for changed code."""
    sections: list[str] = []
    total_len = 0
    seen_symbols: set[tuple[str, str]] = set()
    for df in diff_files:
        if df.is_binary:
            continue
        rel = df.display_path.replace("\\", "/").lstrip("/")
        suffix = Path(rel).suffix.lower()
        if is_sensitive_repo_path(rel):
            continue
        if suffix != ".py" and suffix not in _JS_EXTS and suffix not in {".go", ".rs"}:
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
        pathspecs = _language_pathspecs(rel)
        entries: list[tuple[bool, int, int, str, list[str]]] = []

        if suffix == ".py":
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    end_ln = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
                    touches_changed = not changed_lines or any(node.lineno <= ln <= end_ln for ln in changed_lines)
                    if not touches_changed:
                        continue
                    if node.name == "__init__" and not (changed_lines and any(node.lineno <= ln <= end_ln for ln in changed_lines)):
                        continue
                    entries.append((isinstance(node, ast.ClassDef), node.lineno, end_ln, node.name, _extract_callees(node)))
            # Prefer innermost functions/methods before outer classes
            entries.sort(key=lambda item: (item[0], item[1]))
        else:
            for start_ln, end_ln, name, sym_callees in _extract_brace_symbols(src, suffix):
                if not changed_lines or any(start_ln <= ln <= end_ln for ln in changed_lines):
                    entries.append((False, start_ln, end_ln, name, sym_callees))

        for _, lineno, end_ln, name, callees in entries:
            if len(seen_symbols) >= max_symbols:
                break
            if (rel, name) in seen_symbols:
                continue
            seen_symbols.add((rel, name))
            callers, tests = _find_grep_references(
                repo_dir, name, exclude_path=rel, max_hits=4, pathspecs=pathspecs
            )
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

    risk_signals = _extract_diff_risk_signals(diff_files, max_signals=6)
    if risk_signals:
        risk_block = "\nBehavioral risk signals:\n" + "\n".join(risk_signals)
        if total_len + len(risk_block) <= max_chars:
            sections.append(risk_block.lstrip("\n"))
    return "\n".join(sections)
