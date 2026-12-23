from __future__ import annotations

import sys
from pathlib import Path

import pytest

from veripr.secret_store import EncryptedSecretStore


def test_secret_store_fernet_roundtrip_and_no_plaintext_on_disk(tmp_path: Path) -> None:
    store_file = tmp_path / "secrets.enc.json"
    store = EncryptedSecretStore(store_file, force_fernet=True)
    assert store.backend_name() == "fernet_file"

    secret_val = "sk-super-secret-value-987654321"
    store.set_secret("VERIPR_API_KEY", secret_val)
    assert store.list_keys() == ["VERIPR_API_KEY"]

    raw_disk = store_file.read_text(encoding="utf-8")
    assert secret_val not in raw_disk
    assert store.get_secret("VERIPR_API_KEY") == secret_val

    assert store.delete_secret("VERIPR_API_KEY") is True
    assert store.delete_secret("VERIPR_API_KEY") is False
    assert store.get_secret("VERIPR_API_KEY") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI test only runs on win32")
def test_secret_store_windows_dpapi_roundtrip_and_no_plaintext(tmp_path: Path, monkeypatch) -> None:
    store_file = tmp_path / "dpapi_secrets.enc.json"
    store = EncryptedSecretStore(store_file)
    assert store.backend_name() == "windows_dpapi"

    secret_val = "vprd_dev1.dpapi-secret-xyz"
    store.set_secret("CLOUD_DEVICE_TOKEN", secret_val)
    raw_disk = store_file.read_text(encoding="utf-8")
    assert secret_val not in raw_disk
    assert "windows_dpapi" in raw_disk
    assert store.get_secret("CLOUD_DEVICE_TOKEN") == secret_val

    monkeypatch.delenv("CLOUD_DEVICE_TOKEN", raising=False)
    loaded = store.load_into_env(overwrite=False)
    assert loaded == ["CLOUD_DEVICE_TOKEN"]
    assert __import__("os").environ["CLOUD_DEVICE_TOKEN"] == secret_val
