from __future__ import annotations

import hashlib
import json
import struct
import uuid

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from veripr.approval_auth import (
    approval_challenge_digest_b64url,
    b64url_encode,
    generate_p256_keypair_pem,
    sign_device_key_payload,
)


def _cbor_uint(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([(major << 5) | n])
    if n < 256:
        return bytes([(major << 5) | 24, n])
    if n < 65536:
        return bytes([(major << 5) | 25]) + struct.pack(">H", n)
    return bytes([(major << 5) | 26]) + struct.pack(">I", n)


def _cbor_encode(obj: object) -> bytes:
    if isinstance(obj, bool):
        return bytes([0xF5 if obj else 0xF4])
    if isinstance(obj, int):
        if obj >= 0:
            return _cbor_uint(0, obj)
        return _cbor_uint(1, -1 - obj)
    if isinstance(obj, bytes):
        return _cbor_uint(2, len(obj)) + obj
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        return _cbor_uint(3, len(raw)) + raw
    if isinstance(obj, dict):
        out = _cbor_uint(5, len(obj))
        for k, v in obj.items():
            out += _cbor_encode(k) + _cbor_encode(v)
        return out
    raise TypeError(f"Unsupported CBOR test type: {type(obj)}")


class FakeWebAuthnAuthenticator:
    """Real P-256 WebAuthn authenticator producing valid CBOR attestationObject & assertion signatures."""

    def __init__(self, *, rp_id: str = "testserver", origin: str = "http://testserver") -> None:
        self.rp_id = rp_id
        self.origin = origin
        self.cred_id = uuid.uuid4().bytes
        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.sign_count = 0

    def registration_payload(
        self,
        reg_opts: dict[str, object],
        *,
        uv: bool = True,
        up: bool = True,
        fmt: str = "none",
        cross_origin: bool = False,
        bad_packed_sig: bool = False,
    ) -> dict[str, str]:
        self.sign_count += 1
        nums = self.priv.public_key().public_numbers()
        cose = {
            1: 2,
            3: -7,
            -1: 1,
            -2: nums.x.to_bytes(32, "big"),
            -3: nums.y.to_bytes(32, "big"),
        }
        flags = (0x01 if up else 0) | (0x04 if uv else 0) | 0x40
        rp_hash = hashlib.sha256(self.rp_id.encode("utf-8")).digest()
        aaguid = b"\x00" * 16
        auth_data = (
            rp_hash
            + bytes([flags])
            + struct.pack(">I", self.sign_count)
            + aaguid
            + struct.pack(">H", len(self.cred_id))
            + self.cred_id
            + _cbor_encode(cose)
        )
        client_data = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": reg_opts["challenge"],
                "origin": self.origin,
                "crossOrigin": cross_origin,
            }
        ).encode("utf-8")
        if fmt == "packed":
            signed = auth_data + hashlib.sha256(client_data).digest()
            sig = self.priv.sign(signed, ec.ECDSA(hashes.SHA256()))
            if bad_packed_sig:
                sig = bytes([sig[0] ^ 0xFF]) + sig[1:]
            att_stmt: dict[str, object] = {"alg": -7, "sig": sig}
        else:
            att_stmt = {}
        att_obj = _cbor_encode({"fmt": fmt, "authData": auth_data, "attStmt": att_stmt})
        return {
            "challenge_id": str(reg_opts["challenge_id"]),
            "credential_id_b64": b64url_encode(self.cred_id),
            "client_data_json_b64": b64url_encode(client_data),
            "attestation_object_b64": b64url_encode(att_obj),
        }

    def assertion_proof(
        self,
        canonical_message: str,
        *,
        uv: bool = True,
        up: bool = True,
        rp_id: str | None = None,
        origin: str | None = None,
        sign_count: int | None = None,
        cross_origin: bool = False,
    ) -> dict[str, object]:
        if sign_count is None:
            self.sign_count += 1
            eff_sc = self.sign_count
        else:
            eff_sc = sign_count
        flags = (0x01 if up else 0) | (0x04 if uv else 0)
        eff_rp = rp_id if rp_id is not None else self.rp_id
        eff_orig = origin if origin is not None else self.origin
        rp_hash = hashlib.sha256(eff_rp.encode("utf-8")).digest()
        auth_data = rp_hash + bytes([flags]) + struct.pack(">I", eff_sc)
        client_data = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": approval_challenge_digest_b64url(canonical_message.encode("utf-8")),
                "origin": eff_orig,
                "crossOrigin": cross_origin,
            }
        ).encode("utf-8")
        signed = auth_data + hashlib.sha256(client_data).digest()
        sig = self.priv.sign(signed, ec.ECDSA(hashes.SHA256()))
        return {
            "proof_type": "webauthn",
            "credential_id": b64url_encode(self.cred_id),
            "signature_b64": b64url_encode(sig),
            "authenticator_data_b64": b64url_encode(auth_data),
            "client_data_json_b64": b64url_encode(client_data),
            "user_presence_confirmed": up,
            "confirmation_method": "hardware_key",
        }


def enroll_webauthn_on_client(
    client,
    auth: FakeWebAuthnAuthenticator,
    *,
    cloud: bool = False,
    headers=None,
    label: str = "Test Passkey",
    enrollment_token: str = "",
    store=None,
    owner_id: str = "local",
    fmt: str = "none",
) -> dict[str, object]:
    tok = enrollment_token
    if not tok:
        target_store = store
        if target_store is None:
            from veripr.memory import VeriPRMemoryStore

            cp = client.app.state.control_plane
            target_store = cp if cloud else VeriPRMemoryStore(cp.db_path)
        tok = target_store.issue_enrollment_token(owner_id, label=label)["enrollment_token"]

    prefix = "/api/cloud" if cloud else "/api/auth"
    opts = client.post(
        f"{prefix}/approval-credentials/webauthn/register/options",
        json={"label": label, "enrollment_token": tok},
        headers=headers or {},
    )
    assert opts.status_code == 200, opts.text
    reg = auth.registration_payload(opts.json(), fmt=fmt)
    reg["label"] = label
    reg["enrollment_token"] = tok
    res = client.post(f"{prefix}/approval-credentials/webauthn/register/verify", json=reg, headers=headers or {})
    assert res.status_code == 200, res.text
    return res.json()["credential"]


def make_device_key_proof(
    priv_pem: str,
    credential_id: str,
    canonical_message: str,
    *,
    user_presence_confirmed: bool = True,
    confirmation_method: str = "biometric",
) -> dict[str, object]:
    return {
        "proof_type": "device_key",
        "credential_id": credential_id,
        "signature_b64": sign_device_key_payload(priv_pem, canonical_message.encode("utf-8")),
        "user_presence_confirmed": user_presence_confirmed,
        "confirmation_method": confirmation_method,
    }


__all__ = [
    "FakeWebAuthnAuthenticator",
    "enroll_webauthn_on_client",
    "generate_p256_keypair_pem",
    "make_device_key_proof",
]
