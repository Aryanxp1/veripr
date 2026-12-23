from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_PATH = _ROOT / "benchmarks" / "repo_test_configs.json"


def _image_exists(image_tag: str) -> bool:
    proc = subprocess.run(
        ["docker", "image", "inspect", image_tag],
        capture_output=True,
        timeout=15,
        check=False,
    )
    return proc.returncode == 0


def build_images(*, only_repos: set[str] | None = None, rebuild: bool = False) -> int:
    cfg: dict[str, Any] = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    repos: dict[str, Any] = cfg.get("repos", {})
    built = 0
    skipped = 0
    failed = 0

    for repo_slug, spec in repos.items():
        if only_repos and repo_slug not in only_repos:
            continue
        if not spec.get("runnable_offline"):
            skipped += 1
            continue
        image_tag = str(spec["image"])
        base_image = str(spec.get("base_image", "python:3.12-slim"))
        pkgs = [str(p) for p in spec.get("pip_packages", [])]
        if not rebuild and _image_exists(image_tag):
            print(f"[cached] {repo_slug} -> {image_tag}", flush=True)
            built += 1
            continue
        with tempfile.TemporaryDirectory(prefix="veripr-bench-img-") as tmp:
            dockerfile = Path(tmp) / "Dockerfile"
            install_line = (
                f"RUN pip install --no-cache-dir {' '.join(pkgs)}\n"
                if pkgs
                else ""
            )
            dockerfile.write_text(
                f"FROM {base_image}\n"
                "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1\n"
                f"{install_line}",
                encoding="utf-8",
            )
            print(f"[build] {repo_slug} -> {image_tag} ({', '.join(pkgs)})", flush=True)
            proc = subprocess.run(
                ["docker", "build", "-t", image_tag, tmp],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                check=False,
            )
            if proc.returncode == 0:
                built += 1
                print(f"  OK {image_tag}", flush=True)
            else:
                failed += 1
                tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
                print(f"  FAILED {image_tag}: {' | '.join(tail)}", file=sys.stderr, flush=True)

    print(f"Summary: built/cached={built}, skipped_not_runnable={skipped}, failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    targets = {arg for arg in sys.argv[1:] if not arg.startswith("--")} or None
    rebuild = "--rebuild" in sys.argv[1:]
    raise SystemExit(build_images(only_repos=targets, rebuild=rebuild))
