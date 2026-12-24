from __future__ import annotations

import os
import tempfile
from pathlib import Path


def _dir_is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".veripr_write_probe_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def candidate_veripr_homes() -> list[Path]:
    """Return ordered VeriPR state directories (honoring VERIPR_HOME when explicitly set)."""
    custom = (os.getenv("VERIPR_HOME") or "").strip()
    if custom:
        return [Path(custom).expanduser()]
    raw = [
        Path.home() / ".veripr",
        Path.cwd() / ".veripr",
        Path(tempfile.gettempdir()) / "veripr",
    ]
    out: list[Path] = []
    seen: set[str] = set()
    for path in raw:
        key = str(path.resolve()) if path.is_absolute() else str(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def resolve_veripr_home() -> Path:
    """Return the first writable VeriPR state directory without crashing on read-only $HOME."""
    candidates = candidate_veripr_homes()
    if (os.getenv("VERIPR_HOME") or "").strip():
        target = candidates[0]
        target.mkdir(parents=True, exist_ok=True)
        return target
    for candidate in candidates:
        if _dir_is_writable(candidate):
            return candidate
    fallback = candidates[-1]
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def candidate_db_paths() -> list[Path]:
    """Return ordered SQLite DB paths (strict single entry when VERIPR_DB_PATH is set)."""
    custom = (os.getenv("VERIPR_DB_PATH") or "").strip()
    if custom:
        return [Path(custom).expanduser()]
    return [home / "veripr.db" for home in candidate_veripr_homes()]
