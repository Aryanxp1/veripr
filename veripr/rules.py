from __future__ import annotations

import json
import re
import shutil
from pathlib import Path, PurePosixPath

from .models import DiffFile

_DEFAULT_RULES_DIR = Path(__file__).resolve().parent.parent / ".veripr"
_SNIFFER_MARKERS = ("@app.post", "@router.post", "jwt", "authorization", 'execute(f"', "sqlite3.connect")
_BRACE_RE = re.compile(r"\{([^{}]+)\}")


def _expand_braces(pattern: str) -> list[str]:
    match = _BRACE_RE.search(pattern)
    if not match:
        return [pattern]
    prefix = pattern[: match.start()]
    suffix = pattern[match.end() :]
    options = [opt.strip() for opt in match.group(1).split(",") if opt.strip()]
    results: list[str] = []
    for opt in options:
        results.extend(_expand_braces(f"{prefix}{opt}{suffix}"))
    return results


def _glob_matches(rel_path: str, pattern: str) -> bool:
    posix = rel_path.replace("\\", "/").lstrip("./")
    for expanded in _expand_braces(pattern):
        p = PurePosixPath(posix)
        if p.match(expanded):
            return True
        if expanded.startswith("**/") and p.match(expanded[3:]):
            return True
    return False


class TeamRuleEngine:
    """Ordered glob + content-sniffing team rule resolver (modelled after OCR's rules engine)."""

    def __init__(self, repo_path: str | Path | None = None) -> None:
        self.rules_dir = self._select_rules_dir(repo_path)
        manifest = json.loads((self.rules_dir / "rules.json").read_text(encoding="utf-8"))
        self.default_rule_name: str = manifest.get("default_rule", "default.md")
        self.path_rule_map: list[tuple[str, str]] = list(manifest.get("path_rule_map", {}).items())
        self._rule_cache: dict[str, str] = {}

    @staticmethod
    def _select_rules_dir(repo_path: str | Path | None) -> Path:
        if repo_path is not None:
            candidate = Path(repo_path).resolve() / ".veripr"
            if (candidate / "rules.json").is_file() and (candidate / "rules").is_dir():
                return candidate
        return _DEFAULT_RULES_DIR

    def read_rule_doc(self, rule_name: str) -> str:
        if rule_name in self._rule_cache:
            return self._rule_cache[rule_name]
        rule_file = (self.rules_dir / "rules" / rule_name).resolve()
        rules_root = (self.rules_dir / "rules").resolve()
        if rule_file.parent != rules_root or not rule_file.is_file():
            fallback = _DEFAULT_RULES_DIR / "rules" / "default.md"
            text = fallback.read_text(encoding="utf-8") if fallback.is_file() else ""
        else:
            text = rule_file.read_text(encoding="utf-8")
        self._rule_cache[rule_name] = text.strip()
        return self._rule_cache[rule_name]

    def resolve_for_file(self, diff_file: DiffFile) -> tuple[str, str]:
        """Return (rule_filename, rule_text) for a diff file using path rules + content sniffers."""
        rel_path = diff_file.display_path
        matched_name = self.default_rule_name
        for pattern, rule_name in self.path_rule_map:
            if _glob_matches(rel_path, pattern):
                matched_name = rule_name
                break

        # Content sniffer upgrade: files handling HTTP/auth/SQL automatically inherit security_api.md
        snippet = (diff_file.raw_diff + "\n" + diff_file.new_content[:4000]).lower()
        if matched_name != "security_api.md" and any(marker in snippet for marker in _SNIFFER_MARKERS):
            base_text = self.read_rule_doc(matched_name)
            sec_text = self.read_rule_doc("security_api.md")
            return f"{matched_name}+security_api.md", f"{base_text}\n\n{sec_text}".strip()

        return matched_name, self.read_rule_doc(matched_name)

    def describe_rules(self) -> dict[str, object]:
        """Return structured metadata and markdown text for all active team rules."""
        rules_folder = self.rules_dir / "rules"
        docs: list[dict[str, object]] = []
        if rules_folder.is_dir():
            for md_file in sorted(rules_folder.glob("*.md")):
                text = md_file.read_text(encoding="utf-8", errors="replace").strip()
                docs.append(
                    {
                        "name": md_file.name,
                        "content": text,
                        "line_count": len(text.splitlines()),
                        "is_default": md_file.name == self.default_rule_name,
                    }
                )
        return {
            "rules_dir": str(self.rules_dir),
            "is_repo_custom": self.rules_dir.resolve() != _DEFAULT_RULES_DIR.resolve(),
            "default_rule": self.default_rule_name,
            "path_rule_map": [{"pattern": pat, "rule": rname} for pat, rname in self.path_rule_map],
            "content_sniffer_triggers": list(_SNIFFER_MARKERS),
            "rules": docs,
        }


def scaffold_repo_rules(repo_path: str | Path, *, force: bool = False) -> dict[str, object]:
    """Copy VeriPR's starter .veripr/ rules directory into a repository without clobbering existing rules."""
    target_repo = Path(repo_path).resolve()
    if not target_repo.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")

    dest_dir = target_repo / ".veripr"
    dest_rules = dest_dir / "rules"
    dest_rules.mkdir(parents=True, exist_ok=True)

    created: list[str] = []
    skipped: list[str] = []

    manifest_src = _DEFAULT_RULES_DIR / "rules.json"
    manifest_dst = dest_dir / "rules.json"
    if manifest_src.is_file():
        if force or not manifest_dst.exists():
            shutil.copy2(manifest_src, manifest_dst)
            created.append(".veripr/rules.json")
        else:
            skipped.append(".veripr/rules.json")

    src_rules = _DEFAULT_RULES_DIR / "rules"
    if src_rules.is_dir():
        for md in sorted(src_rules.glob("*.md")):
            dst = dest_rules / md.name
            rel = f".veripr/rules/{md.name}"
            if force or not dst.exists():
                shutil.copy2(md, dst)
                created.append(rel)
            else:
                skipped.append(rel)

    return {
        "repo_path": str(target_repo),
        "rules_dir": str(dest_dir),
        "created": created,
        "skipped": skipped,
    }
