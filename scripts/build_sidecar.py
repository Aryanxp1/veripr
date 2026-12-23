from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARIES_DIR = ROOT / "desktop" / "src-tauri" / "binaries"


def _detect_target_triples() -> list[str]:
    machine = platform.machine().lower()
    if sys.platform == "win32":
        if "arm" in machine:
            return ["aarch64-pc-windows-msvc"]
        return ["x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu"]
    if sys.platform == "darwin":
        return ["aarch64-apple-darwin" if "arm" in machine else "x86_64-apple-darwin"]
    return ["aarch64-unknown-linux-gnu" if "arm" in machine else "x86_64-unknown-linux-gnu"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build VeriPR PyInstaller sidecar binary for Tauri 2")
    parser.add_argument("--target", action="append", default=None, help="Explicit Rust target triple(s)")
    parser.add_argument("--skip-frontend", action="store_true", help="Reuse existing veripr/web assets")
    args = parser.parse_args(argv)

    if not args.skip_frontend and not (ROOT / "veripr" / "web" / "index.html").is_file():
        print("Building frontend assets first...", flush=True)
        subprocess.run(["npm", "run", "build"], cwd=str(ROOT / "frontend"), check=True, shell=(sys.platform == "win32"))

    BINARIES_DIR.mkdir(parents=True, exist_ok=True)
    dist_dir = ROOT / "build" / "sidecar_dist"
    work_dir = ROOT / "build" / "sidecar_work"
    spec_dir = ROOT / "desktop"

    sep = ";" if sys.platform == "win32" else ":"
    web_src = str(ROOT / "veripr" / "web")
    entry = str(ROOT / "veripr" / "sidecar_main.py")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--clean",
        "--noconfirm",
        "--name",
        "veripr-backend",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--add-data",
        f"{web_src}{sep}veripr/web",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols",
        "--hidden-import",
        "uvicorn.protocols.http",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "websockets",
        "--hidden-import",
        "websockets.asyncio.client",
        "--hidden-import",
        "cryptography.fernet",
        "--collect-submodules",
        "veripr",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "tkinter",
        entry,
    ]
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ROOT / '.venv' / 'Lib' / 'site-packages'}{sep}{ROOT}"
    print("Running PyInstaller:", " ".join(cmd[:10]), "...", flush=True)
    subprocess.run(cmd, cwd=str(ROOT), env=env, check=True)

    ext = ".exe" if sys.platform == "win32" else ""
    built = dist_dir / f"veripr-backend{ext}"
    if not built.is_file():
        raise FileNotFoundError(f"Expected built sidecar at {built}")

    triples = args.target or _detect_target_triples()
    for triple in triples:
        dest = BINARIES_DIR / f"veripr-backend-{triple}{ext}"
        shutil.copy2(built, dest)
        print(f"Copied sidecar -> {dest} ({dest.stat().st_size:,} bytes)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
