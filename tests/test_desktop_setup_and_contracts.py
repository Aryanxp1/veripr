from __future__ import annotations

import re
from pathlib import Path

from veripr import control_plane_models as cpm
from veripr.control_plane_models import DesktopSetupRequest
from veripr.desktop_setup import (
    detect_local_dependencies,
    is_repo_path_allowed,
    load_desktop_config,
    save_allowed_repos,
    save_desktop_setup,
)
from veripr.secret_store import EncryptedSecretStore


def test_detect_dependencies_and_setup_wizard_persists_encrypted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VERIPR_API_KEY", raising=False)
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)

    store = EncryptedSecretStore(tmp_path / "secrets.enc.json")
    cfg_path = tmp_path / "desktop_config.json"
    repo_dir = tmp_path / "my-repo"
    repo_dir.mkdir()

    initial = detect_local_dependencies(store, config_path=cfg_path)
    assert initial.setup_completed is False
    dep_ids = {d.id for d in initial.dependencies}
    assert {"git", "docker", "python", "llm_provider", "future_agi", "trajectdb", "secret_store"} <= dep_ids

    updated = save_desktop_setup(
        DesktopSetupRequest(
            provider_preset="gemini",
            api_key="gm-secret-test-key",
            fi_api_key="fi-test-key",
            fi_secret_key="fi-test-secret",
            allowed_repos=[str(repo_dir)],
        ),
        store,
        config_path=cfg_path,
    )
    assert updated.setup_completed is True
    assert updated.provider_preset == "gemini"
    assert "VERIPR_API_KEY" in updated.configured_secrets
    assert "FI_API_KEY" in updated.configured_secrets
    assert "FI_SECRET_KEY" in updated.configured_secrets

    # Ensure plaintext API key is never written into desktop_config.json
    cfg_raw = cfg_path.read_text(encoding="utf-8")
    assert "gm-secret-test-key" not in cfg_raw
    assert "fi-test-secret" not in cfg_raw
    assert store.get_secret("VERIPR_API_KEY") == "gm-secret-test-key"

    # Allowed repo containment checks
    saved_repos = load_desktop_config(cfg_path)["allowed_repos"]
    assert is_repo_path_allowed(str(repo_dir), saved_repos) is True
    assert is_repo_path_allowed(str(repo_dir / "src"), saved_repos) is True
    assert is_repo_path_allowed(str(tmp_path / "other-repo"), saved_repos) is False

    new_list = save_allowed_repos([], cfg_path)
    assert new_list == []
    assert is_repo_path_allowed(str(repo_dir), new_list) is False


def test_pydantic_and_typescript_shared_contract_field_parity() -> None:
    root = Path(__file__).resolve().parent.parent
    ts_text = (root / "packages" / "shared-contracts" / "src" / "index.ts").read_text(encoding="utf-8")

    models_to_check = [
        cpm.DeviceCapabilities,
        cpm.PairingStartRequest,
        cpm.PairingStartResponse,
        cpm.PairingCompleteRequest,
        cpm.DeviceRecord,
        cpm.PairingCompleteResponse,
        cpm.JobCreateRequest,
        cpm.JobEvent,
        cpm.JobRecord,
        cpm.SyncedObservationSummary,
        cpm.SyncedFindingSummary,
        cpm.SyncedRunPayload,
        cpm.PushTokenRegisterRequest,
        cpm.PushTokenRecord,
        cpm.NotificationRecord,
        cpm.DependencyCheckItem,
        cpm.DesktopDependenciesReport,
        cpm.DesktopSetupRequest,
        cpm.DesktopPairRequest,
        cpm.AllowedReposUpdateRequest,
        cpm.WsHelloFrame,
        cpm.WsHeartbeatFrame,
        cpm.WsJobDispatchFrame,
        cpm.WsJobProgressFrame,
        cpm.WsJobResultFrame,
        cpm.WsJobErrorFrame,
        cpm.WsJobCancelFrame,
    ]
    for model_cls in models_to_check:
        name = model_cls.__name__
        match = re.search(rf"export interface {name}\s*\{{(.*?)\}}", ts_text, re.DOTALL)
        assert match is not None, f"Missing TypeScript interface {name}"
        body = match.group(1)
        ts_fields = set(re.findall(r"^\s*([A-Za-z0-9_]+)\??\s*:", body, re.MULTILINE))
        py_fields = set(model_cls.model_fields.keys())
        assert py_fields == ts_fields, f"Contract mismatch for {name}: py={py_fields} vs ts={ts_fields}"
