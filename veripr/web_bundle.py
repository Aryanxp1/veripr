from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _PACKAGE_DIR.parent
_FRONTEND_DIR = _REPO_ROOT / "frontend"
_WEB_DIR = _PACKAGE_DIR / "web"

_SOURCE_FILES = (
    "index.html",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "vite.config.ts",
    "vite.config.js",
)


def frontend_source_dir() -> Path:
    return _FRONTEND_DIR


def web_bundle_dir() -> Path:
    return _WEB_DIR


def frontend_source_present(frontend_dir: Path | None = None) -> bool:
    root = frontend_dir or _FRONTEND_DIR
    return (root / "package.json").is_file() and (root / "src").is_dir()


def _newest_mtime(paths: list[Path]) -> float:
    newest = 0.0
    for path in paths:
        if not path.exists():
            continue
        if path.is_file():
            newest = max(newest, path.stat().st_mtime)
            continue
        for child in path.rglob("*"):
            if child.is_file():
                newest = max(newest, child.stat().st_mtime)
    return newest


def source_mtime(frontend_dir: Path | None = None) -> float:
    root = frontend_dir or _FRONTEND_DIR
    watched = [root / "src"]
    watched.extend(root / name for name in _SOURCE_FILES)
    return _newest_mtime(watched)


def bundle_mtime(web_dir: Path | None = None) -> float:
    root = web_dir or _WEB_DIR
    index = root / "index.html"
    if not index.is_file():
        return 0.0
    newest = index.stat().st_mtime
    assets = root / "assets"
    if assets.is_dir():
        newest = max(newest, _newest_mtime([assets]))
    return newest


def bundle_is_stale(frontend_dir: Path | None = None, web_dir: Path | None = None) -> bool:
    if not frontend_source_present(frontend_dir):
        return False
    web = web_dir or _WEB_DIR
    if not (web / "index.html").is_file():
        return True
    return source_mtime(frontend_dir) > bundle_mtime(web)


def ensure_frontend_bundle(*, force: bool = False) -> str:
    """Rebuild veripr/web when local frontend source is newer than the served bundle."""
    if not frontend_source_present():
        if (_WEB_DIR / "index.html").is_file():
            return "packaged"
        raise FileNotFoundError("VeriPR web bundle is missing and frontend source is not available.")
    if not force and not bundle_is_stale():
        return "current"

    npm = shutil.which("npm")
    if not npm:
        if (_WEB_DIR / "index.html").is_file():
            print(
                "Frontend source is newer than veripr/web, and npm is not available. "
                "Serving the existing bundle. Run `cd frontend && npm run build` to refresh it.",
                file=sys.stderr,
            )
            return "stale"
        raise RuntimeError("VeriPR web bundle is missing. Install Node.js and run `cd frontend && npm ci && npm run build`.")

    if not (_FRONTEND_DIR / "node_modules").is_dir():
        print("Installing frontend dependencies…", flush=True)
        subprocess.run([npm, "ci"], cwd=str(_FRONTEND_DIR), check=True, shell=(sys.platform == "win32"))

    print("Frontend source is newer than veripr/web; rebuilding the Studio bundle…", flush=True)
    subprocess.run([npm, "run", "build"], cwd=str(_FRONTEND_DIR), check=True, shell=(sys.platform == "win32"))
    return "rebuilt"
