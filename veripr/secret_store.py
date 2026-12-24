from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import stat
import sys
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .paths import resolve_veripr_home


def _write_private_bytes(path: Path, data: bytes) -> None:
    """Create or overwrite a file with owner-only 0600 permissions from initial open."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, stat.S_IRUSR | stat.S_IWUSR)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _default_store_path() -> Path:
    custom = (os.getenv("VERIPR_SECRET_STORE_PATH") or "").strip()
    if custom:
        path = Path(custom).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return resolve_veripr_home() / "secrets.enc.json"


if sys.platform == "win32":
    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = ctypes.wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(ctypes.wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = ctypes.wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _dpapi_protect(plaintext: bytes) -> bytes:
        buf = ctypes.create_string_buffer(plaintext, len(plaintext))
        blob_in = _DataBlob(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DataBlob()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "VeriPR",
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError(f"Windows DPAPI CryptProtectData failed (err={ctypes.GetLastError()})")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))

    def _dpapi_unprotect(ciphertext: bytes) -> bytes:
        buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
        blob_in = _DataBlob(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DataBlob()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError(f"Windows DPAPI CryptUnprotectData failed (err={ctypes.GetLastError()})")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


class EncryptedSecretStore:
    """
    User-scoped encrypted secret storage for desktop & local bridge credentials.
    - Windows: Windows DPAPI (crypt32.dll CryptProtectData/CryptUnprotectData)
    - Non-Windows / forced fallback: Fernet symmetric encryption with 0600 keyfile
    """

    def __init__(self, store_path: str | Path | None = None, *, force_fernet: bool = False) -> None:
        self.store_path = Path(store_path) if store_path else _default_store_path()
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._key_path = self.store_path.with_suffix(".key")
        self._use_dpapi = sys.platform == "win32" and not force_fernet
        self._lock = threading.Lock()

    def backend_name(self) -> str:
        return "windows_dpapi" if self._use_dpapi else "fernet_file"

    def _load_or_create_fernet(self) -> Fernet:
        if self._key_path.is_file():
            raw = self._key_path.read_bytes().strip()
            return Fernet(raw)
        key = Fernet.generate_key()
        _write_private_bytes(self._key_path, key)
        return Fernet(key)

    def _encrypt(self, value: str) -> str:
        data = value.encode("utf-8")
        if self._use_dpapi:
            ct = _dpapi_protect(data)
            return base64.b64encode(ct).decode("ascii")
        return self._load_or_create_fernet().encrypt(data).decode("ascii")

    def _decrypt(self, token: str, backend: str) -> str:
        if backend == "windows_dpapi":
            if sys.platform != "win32":
                raise RuntimeError("Cannot decrypt windows_dpapi secret on non-Windows host.")
            raw = base64.b64decode(token.encode("ascii"))
            return _dpapi_unprotect(raw).decode("utf-8")
        if backend == "fernet_file":
            try:
                return self._load_or_create_fernet().decrypt(token.encode("ascii")).decode("utf-8")
            except InvalidToken as exc:
                raise RuntimeError("Failed to decrypt Fernet secret entry.") from exc
        raise ValueError(f"Unsupported secret backend: {backend!r}")

    def _read_file(self) -> dict[str, dict[str, str]]:
        if not self.store_path.is_file():
            return {}
        try:
            parsed = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        entries = parsed.get("entries") if isinstance(parsed, dict) else None
        if not isinstance(entries, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for k, v in entries.items():
            if isinstance(v, dict) and "backend" in v and "ciphertext" in v:
                out[str(k)] = {"backend": str(v["backend"]), "ciphertext": str(v["ciphertext"])}
        return out

    def _write_file(self, entries: dict[str, dict[str, str]]) -> None:
        payload = {"version": 1, "backend": self.backend_name(), "entries": entries}
        tmp = self.store_path.with_suffix(".tmp")
        _write_private_bytes(tmp, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
        os.replace(tmp, self.store_path)

    def set_secret(self, key: str, value: str) -> None:
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("Secret key must not be empty.")
        with self._lock:
            entries = self._read_file()
            entries[clean_key] = {
                "backend": self.backend_name(),
                "ciphertext": self._encrypt(value),
            }
            self._write_file(entries)

    def get_secret(self, key: str) -> str | None:
        clean_key = key.strip()
        with self._lock:
            entry = self._read_file().get(clean_key)
        if not entry:
            return None
        return self._decrypt(entry["ciphertext"], entry["backend"])

    def delete_secret(self, key: str) -> bool:
        clean_key = key.strip()
        with self._lock:
            entries = self._read_file()
            if clean_key not in entries:
                return False
            del entries[clean_key]
            self._write_file(entries)
            return True

    def list_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._read_file().keys())

    def load_into_env(self, *, overwrite: bool = False) -> list[str]:
        loaded: list[str] = []
        with self._lock:
            entries = self._read_file()
        for key, entry in entries.items():
            if not overwrite and os.getenv(key):
                continue
            try:
                val = self._decrypt(entry["ciphertext"], entry["backend"])
            except Exception:
                continue
            os.environ[key] = val
            loaded.append(key)
        return loaded
