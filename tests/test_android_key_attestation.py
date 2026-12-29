from __future__ import annotations

import base64
import datetime
import hashlib
import json
import struct

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from veripr.approval_auth import verify_webauthn_registration

_ANDROID_KEY_ATT_OID = x509.ObjectIdentifier("1.3.6.1.4.1.11129.2.1.17")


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


def _der_len(n: int) -> bytes:
    if n < 128:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(body)) + body


def _der_high_ctx(tag_num: int, inner: bytes) -> bytes:
    if tag_num < 31:
        tag_bytes = bytes([0xA0 | tag_num])
    else:
        chunks = [tag_num & 0x7F]
        v = tag_num >> 7
        while v:
            chunks.append(0x80 | (v & 0x7F))
            v >>= 7
        tag_bytes = bytes([0xBF, *reversed(chunks)])
    return tag_bytes + _der_len(len(inner)) + inner


def _encode_android_key_description(
    challenge: bytes,
    *,
    origin: int = 0,
    purposes: tuple[int, ...] = (2,),
    include_all_applications_sw: bool = False,
    include_all_applications_tee: bool = False,
) -> bytes:
    int_v3 = _der_tlv(0x02, b"\x03")
    enum_tee = _der_tlv(0x0A, b"\x01")
    ch_tlv = _der_tlv(0x04, challenge)
    uid_tlv = _der_tlv(0x04, b"")

    sw_items = b""
    if include_all_applications_sw:
        sw_items += _der_high_ctx(600, _der_tlv(0x05, b""))
    sw_seq = _der_tlv(0x30, sw_items)

    tee_items = b""
    if purposes:
        p_body = b"".join(_der_tlv(0x02, bytes([p])) for p in purposes)
        tee_items += _der_high_ctx(1, _der_tlv(0x31, p_body))
    if include_all_applications_tee:
        tee_items += _der_high_ctx(600, _der_tlv(0x05, b""))
    if origin is not None:
        tee_items += _der_high_ctx(702, _der_tlv(0x02, bytes([origin])))
    tee_seq = _der_tlv(0x30, tee_items)

    return _der_tlv(0x30, int_v3 + enum_tee + int_v3 + enum_tee + ch_tlv + uid_tlv + sw_seq + tee_seq)


def _make_android_cert(
    leaf_priv: ec.EllipticCurvePrivateKey,
    ext_bytes: bytes,
) -> tuple[bytes, str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_priv = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VeriPR Android Test Root CA")])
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
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Android Keystore Leaf")])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_priv.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.UnrecognizedExtension(_ANDROID_KEY_ATT_OID, ext_bytes), critical=False)
        .sign(ca_priv, hashes.SHA256())
    )
    return (
        leaf_cert.public_bytes(serialization.Encoding.DER),
        ca_cert.public_bytes(serialization.Encoding.PEM).decode("ascii"),
    )


def _build_auth_data(rp_id: str, cred_id: bytes, cred_pub: ec.EllipticCurvePublicKey) -> bytes:
    nums = cred_pub.public_numbers()
    cose_bytes = _cbor_encode(
        {1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")}
    )
    return (
        hashlib.sha256(rp_id.encode("utf-8")).digest()
        + bytes([0x01 | 0x04 | 0x40])
        + struct.pack(">I", 0)
        + (b"\x00" * 16)
        + struct.pack(">H", len(cred_id))
        + cred_id
        + cose_bytes
    )


def test_webauthn_android_key_attestation_valid_and_adversarial() -> None:
    rp_id = "veripr.local"
    origin = "http://localhost:3030"
    challenge = _b64u(b"android-key-test-challenge")
    cred_id = b"android-cred-0001"
    cred_priv = ec.generate_private_key(ec.SECP256R1())
    client_data = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode("utf-8")
    client_data_hash = hashlib.sha256(client_data).digest()
    auth_data = _build_auth_data(rp_id, cred_id, cred_priv.public_key())
    sig = cred_priv.sign(auth_data + client_data_hash, ec.ECDSA(hashes.SHA256()))

    good_ext = _encode_android_key_description(client_data_hash, origin=0, purposes=(2,))
    leaf_der, ca_pem = _make_android_cert(cred_priv, good_ext)
    att_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [leaf_der]}, "authData": auth_data}
    )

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
    assert res["attestation_format"] == "android_key_x5c"
    assert res["hardware_attestation_verified"] is True
    assert res["attestation_trust_level"] == "hardware_attested"

    # Wrong attestationChallenge rejected
    bad_ch_der, bad_ch_ca = _make_android_cert(cred_priv, _encode_android_key_description(b"\x22" * 32))
    bad_ch_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [bad_ch_der]}, "authData": auth_data}
    )
    with pytest.raises(ValueError, match="attestationChallenge mismatch"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(bad_ch_obj),
            trusted_roots_pem=bad_ch_ca,
        )

    # allApplications [600] rejected (software or TEE)
    for kw in ({"include_all_applications_sw": True}, {"include_all_applications_tee": True}):
        app_der, app_ca = _make_android_cert(cred_priv, _encode_android_key_description(client_data_hash, **kw))
        app_obj = _cbor_encode(
            {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [app_der]}, "authData": auth_data}
        )
        with pytest.raises(ValueError, match="allApplications"):
            verify_webauthn_registration(
                client_data_json_b64=_b64u(client_data),
                expected_challenge_b64url=challenge,
                expected_rp_id=rp_id,
                allowed_origins={origin},
                attestation_object_b64=_b64u(app_obj),
                trusted_roots_pem=app_ca,
            )

    # Non-generated origin rejected (e.g., KM_ORIGIN_IMPORTED = 2)
    imp_der, imp_ca = _make_android_cert(cred_priv, _encode_android_key_description(client_data_hash, origin=2))
    imp_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [imp_der]}, "authData": auth_data}
    )
    with pytest.raises(ValueError, match="KM_ORIGIN_GENERATED"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(imp_obj),
            trusted_roots_pem=imp_ca,
        )

    # Missing KM_PURPOSE_SIGN (2) rejected
    nop_der, nop_ca = _make_android_cert(cred_priv, _encode_android_key_description(client_data_hash, purposes=(1,)))
    nop_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [nop_der]}, "authData": auth_data}
    )
    with pytest.raises(ValueError, match="KM_PURPOSE_SIGN"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(nop_obj),
            trusted_roots_pem=nop_ca,
        )

    # Mismatched leaf public key rejected
    other_priv = ec.generate_private_key(ec.SECP256R1())
    mk_der, mk_ca = _make_android_cert(other_priv, good_ext)
    mk_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [mk_der]}, "authData": auth_data}
    )
    with pytest.raises(ValueError, match="does not match attested credential key"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(mk_obj),
            trusted_roots_pem=mk_ca,
        )

    # Untrusted root CA rejected
    _, wrong_ca = _make_android_cert(cred_priv, good_ext)
    with pytest.raises(ValueError, match="trusted root CA"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(att_obj),
            trusted_roots_pem=wrong_ca,
        )


def test_webauthn_crl_revocation_blocks_revoked_leaf_and_ignores_forged_crl() -> None:
    rp_id = "veripr.local"
    origin = "http://localhost:3030"
    challenge = _b64u(b"crl-test-challenge")
    cred_id = b"crl-cred-0001"
    cred_priv = ec.generate_private_key(ec.SECP256R1())
    client_data = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode("utf-8")
    client_data_hash = hashlib.sha256(client_data).digest()
    auth_data = _build_auth_data(rp_id, cred_id, cred_priv.public_key())
    sig = cred_priv.sign(auth_data + client_data_hash, ec.ECDSA(hashes.SHA256()))

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_priv = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VeriPR CRL Test Root CA")])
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
    leaf_serial = x509.random_serial_number()
    good_ext = _encode_android_key_description(client_data_hash, origin=0, purposes=(2,))
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Leaf CRL Test")]))
        .issuer_name(ca_name)
        .public_key(cred_priv.public_key())
        .serial_number(leaf_serial)
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.UnrecognizedExtension(_ANDROID_KEY_ATT_OID, good_ext), critical=False)
        .sign(ca_priv, hashes.SHA256())
    )
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    leaf_der = leaf_cert.public_bytes(serialization.Encoding.DER)
    att_obj = _cbor_encode(
        {"fmt": "android-key", "attStmt": {"alg": -7, "sig": sig, "x5c": [leaf_der]}, "authData": auth_data}
    )

    def _build_crl(signer_priv: ec.EllipticCurvePrivateKey, revoked_serial: int | None) -> str:
        builder = (
            x509.CertificateRevocationListBuilder()
            .issuer_name(ca_name)
            .last_update(now - datetime.timedelta(minutes=5))
            .next_update(now + datetime.timedelta(days=1))
        )
        if revoked_serial is not None:
            builder = builder.add_revoked_certificate(
                x509.RevokedCertificateBuilder()
                .serial_number(revoked_serial)
                .revocation_date(now - datetime.timedelta(minutes=1))
                .build()
            )
        return builder.sign(signer_priv, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode("ascii")

    # Unrevoked leaf passes with valid issuer-signed CRL
    clean_crl_pem = _build_crl(ca_priv, revoked_serial=None)
    res_ok = verify_webauthn_registration(
        client_data_json_b64=_b64u(client_data),
        expected_challenge_b64url=challenge,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_b64u(att_obj),
        trusted_roots_pem=ca_pem,
        attestation_crls_pem=clean_crl_pem,
    )
    assert res_ok["hardware_attestation_verified"] is True

    # Revoked leaf serial blocked by valid issuer-signed CRL
    revoked_crl_pem = _build_crl(ca_priv, revoked_serial=leaf_serial)
    with pytest.raises(ValueError, match="revoked"):
        verify_webauthn_registration(
            client_data_json_b64=_b64u(client_data),
            expected_challenge_b64url=challenge,
            expected_rp_id=rp_id,
            allowed_origins={origin},
            attestation_object_b64=_b64u(att_obj),
            trusted_roots_pem=ca_pem,
            attestation_crls_pem=revoked_crl_pem,
        )

    # Forged CRL signed by attacker key does NOT reject a valid leaf
    attacker_priv = ec.generate_private_key(ec.SECP256R1())
    forged_crl_pem = _build_crl(attacker_priv, revoked_serial=leaf_serial)
    res_forged = verify_webauthn_registration(
        client_data_json_b64=_b64u(client_data),
        expected_challenge_b64url=challenge,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_b64u(att_obj),
        trusted_roots_pem=ca_pem,
        attestation_crls_pem=forged_crl_pem,
    )
    assert res_forged["hardware_attestation_verified"] is True


def test_cli_doctor_reports_webauthn_docker_and_storage_diagnostics(capsys: pytest.CaptureFixture[str]) -> None:
    from veripr.cli import main as cli_main

    rc = cli_main(["doctor"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == "0.4.2"
    assert "available" in payload["docker"]
    wa = payload["webauthn_attestation"]
    assert "android-key" in wa["supported_formats"]
    assert "apple" in wa["supported_formats"]
    assert "db_path" in payload["storage"]
    assert "storage_mode" in payload["storage"]
