from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _discover_site_packages(root: Path) -> list[Path]:
    paths: list[Path] = []
    win_site = root / ".venv" / "Lib" / "site-packages"
    if win_site.is_dir():
        paths.append(win_site)
    posix_lib = root / ".venv" / "lib"
    if posix_lib.is_dir():
        for match in sorted(posix_lib.glob("python*/site-packages")):
            if match.is_dir():
                paths.append(match)
    return paths


def _bootstrap_paths() -> None:
    additions = [str(ROOT), *(str(p) for p in _discover_site_packages(ROOT))]
    for entry in reversed(additions):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    existing = os.environ.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p]
    merged = additions + [p for p in parts if p not in additions]
    os.environ["PYTHONPATH"] = os.pathsep.join(merged)


def _missing_core_deps() -> list[str]:
    required = ("dotenv", "uvicorn", "fastapi")
    return [name for name in required if importlib.util.find_spec(name) is None]


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    no_install = False
    passthrough: list[str] = []
    for arg in raw_args:
        if arg == "--no-install":
            no_install = True
        else:
            passthrough.append(arg)

    _bootstrap_paths()

    missing = _missing_core_deps()
    if missing:
        if no_install:
            print(
                f"Missing required dependencies: {', '.join(missing)}. "
                f"Run: {sys.executable} -m pip install -e \"{ROOT}\"",
                file=sys.stderr,
            )
            return 1
        print(f"Installing missing dependencies ({', '.join(missing)})...")
        rc = subprocess.call([sys.executable, "-m", "pip", "install", "-e", str(ROOT)])
        if rc != 0:
            print("Dependency installation failed.", file=sys.stderr)
            return rc
        importlib.invalidate_caches()
        _bootstrap_paths()

    has_open_flag = any(a in ("--open", "--no-open") for a in passthrough)
    cli_args = ["serve"]
    if not has_open_flag:
        cli_args.append("--open")
    cli_args.extend(passthrough)

    from veripr.cli import main as veripr_main

    return int(veripr_main(cli_args))


if __name__ == "__main__":
    raise SystemExit(main())
