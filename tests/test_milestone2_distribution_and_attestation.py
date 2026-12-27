from __future__ import annotations

import base64
import datetime
import hashlib
import json
import re
import struct
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from scripts import generate_desktop_icons
from scripts.generate_release_provenance import generate_provenance, verify_provenance_against_checksums
from veripr.approval_auth import verify_webauthn_registration

_ROOT = Path(__file__).resolve().parent.parent
_SHA_PIN_RE = re.compile(r"^[0-9a-f]{40}$")
_APPLE_ANON_ATT_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _cbor_encode(obj: object) -> bytes:
    if isinstance(obj, int):
        if obj >= 0:
            if obj < 24:
                return bytes([obj])
            if obj < 256:
                return bytes([0x18, obj])
            return bytes([0x19]) + struct.pack(">H", obj)
        val = -1 - obj
        if val < 24:
            return bytes([0x20 | val])
        if val < 256:
            return bytes([0x38, val])
        return bytes([0x39]) + struct.pack(">H", val)
    if isinstance(obj, bytes):
        n = len(obj)
        if n < 24:
            hdr = bytes([0x40 | n])
        elif n < 256:
            hdr = bytes([0x58, n])
        else:
            hdr = bytes([0x59]) + struct.pack(">H", n)
        return hdr + obj
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        n = len(raw)
        if n < 24:
            hdr = bytes([0x60 | n])
        elif n < 256:
            hdr = bytes([0x78, n])
        else:
            hdr = bytes([0x79]) + struct.pack(">H", n)
        return hdr + raw
    if isinstance(obj, list):
        n = len(obj)
        hdr = bytes([0x80 | n]) if n < 24 else bytes([0x98, n])
        return hdr + b"".join(_cbor_encode(i) for i in obj)
    if isinstance(obj, dict):
        n = len(obj)
        hdr = bytes([0xA0 | n]) if n < 24 else bytes([0xB8, n])
        return hdr + b"".join(_cbor_encode(k) + _cbor_encode(v) for k, v in obj.items())
    raise TypeError(f"Unsupported CBOR test type: {type(obj)}")


def _make_ca_and_leaf(
    leaf_priv: ec.EllipticCurvePrivateKey,
    *,
    extra_extensions: list[tuple[x509.ExtensionType, bool]] | None = None,
) -> tuple[x509.Certificate, x509.Certificate, str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_priv = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VeriPR Test Attestation Root CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_priv.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_priv, hashes.SHA256())
    )
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VeriPR Test Authenticator Leaf")])
    builder = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_priv.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    for ext, crit in extra_extensions or []:
        builder = builder.add_extension(ext, critical=crit)
    leaf_cert = builder.sign(ca_priv, hashes.SHA256())
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return ca_cert, leaf_cert, ca_pem


def _build_auth_data_and_cose(
    rp_id: str,
    cred_id: bytes,
    cred_pub: ec.EllipticCurvePublicKey,
) -> tuple[bytes, bytes, bytes]:
    nums = cred_pub.public_numbers()
    x_bytes = nums.x.to_bytes(32, "big")
    y_bytes = nums.y.to_bytes(32, "big")
    cose_key = {1: 2, 3: -7, -1: 1, -2: x_bytes, -3: y_bytes}
    cose_bytes = _cbor_encode(cose_key)
    flags = 0x01 | 0x04 | 0x40  # UP | UV | AT
    aaguid = b"\x00" * 16
    auth_data = (
        hashlib.sha256(rp_id.encode("utf-8")).digest()
        + bytes([flags])
        + struct.pack(">I", 0)
        + aaguid
        + struct.pack(">H", len(cred_id))
        + cred_id
        + cose_bytes
    )
    return auth_data, x_bytes, y_bytes


def test_cross_platform_icons_and_icns_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(generate_desktop_icons, "OUT_DIR", tmp_path)
    assert generate_desktop_icons.main() == 0
    for name in ("32x32.png", "128x128.png", "128x128@2x.png", "icon.png", "icon.ico", "icon.icns"):
        assert (tmp_path / name).is_file(), f"Missing generated icon {name}"

    icns = (tmp_path / "icon.icns").read_bytes()
    assert icns[:4] == b"icns"
    total_len = struct.unpack_from(">I", icns, 4)[0]
    assert total_len == len(icns)
    assert b"ic08" in icns and b"ic09" in icns
    assert (tmp_path / "icon.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_provenance_classifies_cross_platform_installers_honestly(tmp_path: Path) -> None:
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir()
    for fname in (
        "VeriPR_0.3.1_x64-setup.exe",
        "VeriPR_0.3.1_aarch64.dmg",
        "veripr_0.3.1_amd64.deb",
        "veripr-mobile-0.3.1-android-debug.apk",
        "veripr-vscode-0.3.1.vsix",
    ):
        (art_dir / fname).write_bytes(f"data:{fname}".encode("utf-8"))

    out_json = art_dir / "veripr-build-provenance.json"
    doc = generate_provenance(art_dir, output_path=out_json, ref="refs/tags/v0.3.1")
    by_name = {a["name"]: a for a in doc["predicate"]["veriprArtifacts"]}
    assert by_name["VeriPR_0.3.1_aarch64.dmg"]["signing_status"] == "unsigned"
    assert by_name["veripr_0.3.1_amd64.deb"]["signing_status"] == "unsigned"
    assert by_name["VeriPR_0.3.1_x64-setup.exe"]["signing_status"] == "unsigned"
    assert by_name["veripr-mobile-0.3.1-android-debug.apk"]["signing_status"] == "debug-signed"
    assert by_name["veripr-vscode-0.3.1.vsix"]["signing_status"] == "unsigned"
    assert "Apple Developer ID" in doc["predicate"]["signingDisclosure"]

    sums = art_dir / "SHA256SUMS.txt"
    sums.write_text(
        "\n".join(f"{s['digest']['sha256']}  {s['name']}" for s in doc["subject"]) + "\n",
        encoding="utf-8",
    )
    ok, msg = verify_provenance_against_checksums(out_json, sums)
    assert ok is True, msg


def test_release_workflow_has_cross_platform_jobs_marketplace_and_sha_pins() -> None:
    wf_text = (_ROOT / ".github" / "workflows" / "release-desktop-mobile.yml").read_text(encoding="utf-8")
    for job in (
        "windows-desktop:",
        "macos-desktop:",
        "linux-desktop:",
        "mobile-android-apk:",
        "vscode-extension:",
        "verify-checksums:",
        "publish-release:",
        "publish-vscode-marketplace:",
    ):
        assert job in wf_text, f"Missing job {job}"

    uses_refs = re.findall(r"uses:\s*([^\s#]+)", wf_text)
    assert uses_refs
    for ref in uses_refs:
        assert "@" in ref, ref
        sha = ref.rsplit("@", 1)[1]
        assert _SHA_PIN_RE.match(sha), f"Unpinned action ref: {ref}"


def test_webauthn_fido_u2f_attestation_valid_and_adversarial() -> None:
    rp_id = "veripr.local"
    origin = "http://localhost:3030"
    challenge = _b64u(b"u2f-test-challenge-bytes")
    cred_id = b"u2f-cred-id-0001"
    cred_priv = ec.generate_private_key(ec.SECP256R1())
    att_priv = ec.generate_private_key(ec.SECP256R1())
    _, leaf_cert, ca_pem = _make_ca_and_leaf(att_priv)
    _, _, wrong_ca_pem = _make_ca_and_leaf(ec.generate_private_key(ec.SECP256R1()))

    client_data = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode("utf-8")
    auth_data, x_bytes, y_bytes = _build_auth_data_and_cose(rp_id, cred_id, cred_priv.public_key())
    verification_data = (
        b"\x00" + auth_data[:32] + hashlib.sha256(client_data).digest() + cred_id + b"\x04" + x_bytes + y_bytes
    )
    sig = att_priv.sign(verification_data, ec.ECDSA(hashes.SHA256()))
    leaf_der = leaf_cert.public_bytes(serialization.Encoding.DER)

    att_obj = _cbor_encode({"fmt": "fido-u2f", "attStmt": {"sig": sig, "x5c": [leaf_der]}, "authData": auth_data})
    res = verify_webauthn_registration(
        client_data_json_b64=_b64u(client_data),
        expected_challenge_b64url=challenge,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_b64u(att_obj),
        credential_id_b64=_b64u(cred_id),
        trusted_roots_pem=ca_pem,
        require_hardware_attestation=True,
    )
    assert res["attestation_format"] == "fido_u2f"
    assert res["hardware_attestation_verified"] is True
    assert res["attestation_trust_level"] == "hardware_attested"

    # Untrusted root rejected
    with pytest.raises(ValueError, match="trusted root CA"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(att_obj),
            trusted_roots_pem=wrong_ca_pem,
        )

    # Bad signature rejected
    bad_obj = _cbor_encode({"fmt": "fido-u2f", "attStmt": {"sig": b"bad" + sig[3:], "x5c": [leaf_der]}, "authData": auth_data})
    with pytest.raises(ValueError, match="Invalid fido-u2f attestation signature"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(bad_obj),
            trusted_roots_pem=ca_pem,
        )

    # More than 1 cert in x5c rejected per spec
    two_cert_obj = _cbor_encode({"fmt": "fido-u2f", "attStmt": {"sig": sig, "x5c": [leaf_der, leaf_der]}, "authData": auth_data})
    with pytest.raises(ValueError, match="1..1"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(two_cert_obj),
            trusted_roots_pem=ca_pem,
        )


def _encode_apple_nonce_ext(nonce32: bytes) -> bytes:
    oct_tlv = b"\x04\x20" + nonce32
    ctx_tlv = b"\xa1" + bytes([len(oct_tlv)]) + oct_tlv
    return b"\x30" + bytes([len(ctx_tlv)]) + ctx_tlv


def test_webauthn_apple_attestation_valid_and_adversarial() -> None:
    rp_id = "veripr.local"
    origin = "http://localhost:3030"
    challenge = _b64u(b"apple-test-challenge-bytes")
    cred_id = b"apple-cred-id-0001"
    cred_priv = ec.generate_private_key(ec.SECP256R1())
    client_data = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode("utf-8")
    auth_data, _, _ = _build_auth_data_and_cose(rp_id, cred_id, cred_priv.public_key())
    nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()

    good_ext = x509.UnrecognizedExtension(_APPLE_ANON_ATT_OID, _encode_apple_nonce_ext(nonce))
    _, leaf_cert, ca_pem = _make_ca_and_leaf(cred_priv, extra_extensions=[(good_ext, False)])
    leaf_der = leaf_cert.public_bytes(serialization.Encoding.DER)

    att_obj = _cbor_encode({"fmt": "apple", "attStmt": {"x5c": [leaf_der]}, "authData": auth_data})
    res = verify_webauthn_registration(
        client_data_json_b64=_b64u(client_data),
        expected_challenge_b64url=challenge,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_b64u(att_obj),
        credential_id_b64=_b64u(cred_id),
        trusted_roots_pem=ca_pem,
        require_hardware_attestation=True,
    )
    assert res["attestation_format"] == "apple_x5c"
    assert res["hardware_attestation_verified"] is True
    assert res["attestation_trust_level"] == "hardware_attested"

    # Wrong nonce rejected
    wrong_ext = x509.UnrecognizedExtension(_APPLE_ANON_ATT_OID, _encode_apple_nonce_ext(b"\x11" * 32))
    _, bad_nonce_leaf, bad_nonce_ca = _make_ca_and_leaf(cred_priv, extra_extensions=[(wrong_ext, False)])
    bad_nonce_obj = _cbor_encode({"fmt": "apple", "attStmt": {"x5c": [bad_nonce_leaf.public_bytes(serialization.Encoding.DER)]}, "authData": auth_data})
    with pytest.raises(ValueError, match="nonce mismatch"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(bad_nonce_obj),
            trusted_roots_pem=bad_nonce_ca,
        )

    # Mismatched leaf public key rejected
    other_priv = ec.generate_private_key(ec.SECP256R1())
    _, bad_key_leaf, bad_key_ca = _make_ca_and_leaf(other_priv, extra_extensions=[(good_ext, False)])
    bad_key_obj = _cbor_encode({"fmt": "apple", "attStmt": {"x5c": [bad_key_leaf.public_bytes(serialization.Encoding.DER)]}, "authData": auth_data})
    with pytest.raises(ValueError, match="does not match attested credential key"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(bad_key_obj),
            trusted_roots_pem=bad_key_ca,
        )

    # Untrusted root rejected
    _, _, other_ca_pem = _make_ca_and_leaf(ec.generate_private_key(ec.SECP256R1()))
    with pytest.raises(ValueError, match="trusted root CA"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(att_obj),
            trusted_roots_pem=other_ca_pem,
        )


def test_render_persistent_config_wires_automated_sqlite_backup_safely() -> None:
    render_yaml = (_ROOT / "render.persistent.yaml").read_text(encoding="utf-8")
    assert "VERIPR_AUTO_BACKUP_INTERVAL_SECS" in render_yaml
    assert "VERIPR_BACKUP_KEEP" in render_yaml
    start_sh = (_ROOT / "scripts" / "render_start.sh").read_text(encoding="utf-8")
    assert '"$DB_PATH" != /tmp/*' in start_sh
    assert "python -m veripr.cli db backup" in start_sh
    assert "--keep" in start_sh
