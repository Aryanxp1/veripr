from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .control_plane_models import (
    DependencyCheckItem,
    DesktopDependenciesReport,
    DesktopSetupRequest,
    DeviceCapabilities,
)
from .paths import resolve_veripr_home
from .sandbox import docker_daemon_available
from .secret_store import EncryptedSecretStore
from .trajectory import VeriPRTrajectLayer

_PRESET_DEFAULTS: dict[str, dict[str, str]] = {
    "gemini": {
        "VERIPR_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "VERIPR_MODEL": "gemini-3.5-flash-lite",
    },
    "openrouter": {
        "VERIPR_BASE_URL": "https://openrouter.ai/api/v1",
        "VERIPR_MODEL": "nvidia/nemotron-3.5-lightning:free",
    },
    "groq": {
        "VERIPR_BASE_URL": "https://api.groq.com/openai/v1",
        "VERIPR_MODEL": "llama-3.3-70b-versatile",
    },
    "openai": {
        "VERIPR_BASE_URL": "https://api.openai.com/v1",
        "VERIPR_MODEL": "gpt-4o-mini",
    },
    "ollama": {
        "VERIPR_BASE_URL": "http://127.0.0.1:11434/v1",
        "VERIPR_MODEL": "qwen2.5-coder:7b",
    },
}


def _default_config_path() -> Path:
    custom = (os.getenv("VERIPR_DESKTOP_CONFIG_PATH") or "").strip()
    if custom:
        path = Path(custom).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return resolve_veripr_home() / "desktop_config.json"


def load_desktop_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else _default_config_path()
    if not path.is_file():
        return {
            "setup_completed": False,
            "provider_preset": "",
            "model": os.getenv("VERIPR_MODEL") or "gemini-3.5-flash-lite",
            "base_url": os.getenv("VERIPR_BASE_URL") or "",
            "allowed_repos": [],
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            repos = data.get("allowed_repos")
            if not isinstance(repos, list):
                data["allowed_repos"] = []
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "setup_completed": False,
        "provider_preset": "",
        "model": os.getenv("VERIPR_MODEL") or "gemini-3.5-flash-lite",
        "base_url": os.getenv("VERIPR_BASE_URL") or "",
        "allowed_repos": [],
    }


def _write_desktop_config(data: dict[str, Any], config_path: str | Path | None = None) -> None:
    path = Path(config_path) if config_path else _default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def normalize_allowed_repos(repos: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in repos:
        item = (raw or "").strip()
        if not item:
            continue
        real = os.path.realpath(os.path.expanduser(item))
        key = os.path.normcase(real)
        if key not in seen:
            seen.add(key)
            out.append(real)
    return out


def save_allowed_repos(repos: list[str], config_path: str | Path | None = None) -> list[str]:
    cfg = load_desktop_config(config_path)
    normalized = normalize_allowed_repos(repos)
    cfg["allowed_repos"] = normalized
    _write_desktop_config(cfg, config_path)
    return normalized


def is_repo_path_allowed(repo_path: str, allowed_repos: list[str]) -> bool:
    if not allowed_repos:
        return False
    target_real = os.path.normcase(os.path.realpath(os.path.expanduser(repo_path)))
    for root in allowed_repos:
        root_real = os.path.normcase(os.path.realpath(os.path.expanduser(root)))
        try:
            if os.path.commonpath([root_real, target_real]) == root_real:
                return True
        except ValueError:
            continue
    return False


def _probe_git() -> DependencyCheckItem:
    git_bin = shutil.which("git")
    if not git_bin:
        return DependencyCheckItem(
            id="git",
            name="Git CLI",
            ok=False,
            required=True,
            detail="git executable not found on PATH.",
            fix_hint="Install Git for Windows from https://git-scm.com/download/win and restart VeriPR.",
        )
    try:
        res = subprocess.run([git_bin, "--version"], capture_output=True, text=True, timeout=3.0)
        version = (res.stdout or res.stderr).strip()
        return DependencyCheckItem(
            id="git",
            name="Git CLI",
            ok=res.returncode == 0,
            required=True,
            version=version,
            detail=f"Detected at {git_bin}",
        )
    except Exception as exc:
        return DependencyCheckItem(
            id="git",
            name="Git CLI",
            ok=False,
            required=True,
            detail=str(exc),
            fix_hint="Reinstall Git and ensure it is accessible on PATH.",
        )


def _probe_docker() -> DependencyCheckItem:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return DependencyCheckItem(
            id="docker",
            name="Docker Desktop (Sandbox)",
            ok=False,
            required=True,
            detail="docker CLI not found. Patch execution stays strictly unverified.",
            fix_hint="Install Docker Desktop from https://www.docker.com/products/docker-desktop/.",
        )
    ok, msg = docker_daemon_available(timeout=1.5)
    return DependencyCheckItem(
        id="docker",
        name="Docker Desktop (Sandbox)",
        ok=ok,
        required=True,
        version=msg if ok else "",
        detail="Docker daemon reachable for --network=none sandboxing." if ok else msg,
        fix_hint="" if ok else "Start Docker Desktop so VeriPR can verify candidate patches offline.",
    )


def detect_local_dependencies(
    secret_store: EncryptedSecretStore | None = None,
    *,
    config_path: str | Path | None = None,
    cloud_bridge_status: dict[str, Any] | None = None,
) -> DesktopDependenciesReport:
    store = secret_store or EncryptedSecretStore()
    cfg = load_desktop_config(config_path)
    stored_keys = store.list_keys()

    has_llm = bool(
        os.getenv("VERIPR_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or "VERIPR_API_KEY" in stored_keys
    )
    has_fi = bool(
        (os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"))
        or ("FI_API_KEY" in stored_keys and "FI_SECRET_KEY" in stored_keys)
    )
    tdb_status = VeriPRTrajectLayer(timeout=0.5).status()
    tdb_ok = bool(tdb_status.get("reachable"))
    model = str(cfg.get("model") or os.getenv("VERIPR_MODEL") or "gemini-3.5-flash-lite")
    base_url = str(cfg.get("base_url") or os.getenv("VERIPR_BASE_URL") or "")

    deps = [
        _probe_git(),
        _probe_docker(),
        DependencyCheckItem(
            id="python",
            name="VeriPR Backend Runtime",
            ok=True,
            required=True,
            version=platform.python_version(),
            detail="Bundled sidecar" if getattr(sys, "frozen", False) else f"Python {sys.executable}",
        ),
        DependencyCheckItem(
            id="llm_provider",
            name="LLM Provider API Key",
            ok=has_llm,
            required=True,
            version=model,
            detail="API key configured securely." if has_llm else "No LLM API key configured yet.",
            fix_hint="" if has_llm else "Choose a provider preset below and save your API key into encrypted storage.",
        ),
        DependencyCheckItem(
            id="future_agi",
            name="Future AGI TraceAI & Turing Evals",
            ok=has_fi,
            required=False,
            detail="FI_API_KEY and FI_SECRET_KEY configured." if has_fi else "Not configured (evals label as local fallback).",
            fix_hint="" if has_fi else "Optional: add FI_API_KEY and FI_SECRET_KEY for live Turing cloud evaluations.",
        ),
        DependencyCheckItem(
            id="trajectdb",
            name="TrajectDB Trajectory Engine",
            ok=tdb_ok,
            required=False,
            version=str(tdb_status.get("url") or ""),
            detail="Connected for OTLP traces & SQL replay." if tdb_ok else "Optional local server offline (core SQLite works).",
            fix_hint="" if tdb_ok else "Optional: start TrajectDB on 127.0.0.1:4318 from Studio Observatory.",
        ),
        DependencyCheckItem(
            id="secret_store",
            name="Encrypted Secret Store",
            ok=True,
            required=True,
            version=store.backend_name(),
            detail=f"Active backend: {store.backend_name()} ({len(stored_keys)} secret key(s) stored).",
        ),
    ]

    return DesktopDependenciesReport(
        setup_completed=bool(cfg.get("setup_completed", False)),
        provider_preset=str(cfg.get("provider_preset") or ""),
        model=model,
        base_url=base_url,
        allowed_repos=list(cfg.get("allowed_repos") or []),
        secret_store_backend=store.backend_name(),
        configured_secrets=stored_keys,
        dependencies=deps,
        cloud_bridge=cloud_bridge_status or {"paired": False, "connected": False},
    )


def build_device_capabilities(
    secret_store: EncryptedSecretStore | None = None,
) -> DeviceCapabilities:
    store = secret_store or EncryptedSecretStore()
    report = detect_local_dependencies(store)
    by_id = {d.id: d.ok for d in report.dependencies}
    return DeviceCapabilities(
        git=bool(by_id.get("git")),
        docker=bool(by_id.get("docker")),
        trajectdb=bool(by_id.get("trajectdb")),
        future_agi=bool(by_id.get("future_agi")),
        secret_store=store.backend_name(),
        platform=sys.platform,
        app_version=__version__,
    )


def save_desktop_setup(
    req: DesktopSetupRequest,
    secret_store: EncryptedSecretStore | None = None,
    *,
    config_path: str | Path | None = None,
) -> DesktopDependenciesReport:
    store = secret_store or EncryptedSecretStore()
    cfg = load_desktop_config(config_path)

    preset = (req.provider_preset or "").strip().lower()
    if preset and preset in _PRESET_DEFAULTS:
        cfg["provider_preset"] = preset
        defaults = _PRESET_DEFAULTS[preset]
        cfg["base_url"] = (req.base_url or "").strip() or defaults["VERIPR_BASE_URL"]
        cfg["model"] = (req.model or "").strip() or defaults["VERIPR_MODEL"]
    else:
        if req.model.strip():
            cfg["model"] = req.model.strip()
        if req.base_url.strip():
            cfg["base_url"] = req.base_url.strip()

    if req.allowed_repos is not None:
        cfg["allowed_repos"] = normalize_allowed_repos(req.allowed_repos)

    if cfg.get("model"):
        os.environ["VERIPR_MODEL"] = str(cfg["model"])
    if cfg.get("base_url"):
        os.environ["VERIPR_BASE_URL"] = str(cfg["base_url"])

    secret_map = {
        "VERIPR_API_KEY": req.api_key,
        "FI_API_KEY": req.fi_api_key,
        "FI_SECRET_KEY": req.fi_secret_key,
        "GITHUB_TOKEN": req.github_token,
    }
    for env_key, val in secret_map.items():
        if val is not None and val.strip():
            clean = val.strip()
            store.set_secret(env_key, clean)
            os.environ[env_key] = clean

    cfg["setup_completed"] = True
    _write_desktop_config(cfg, config_path)
    return detect_local_dependencies(store, config_path=config_path)
