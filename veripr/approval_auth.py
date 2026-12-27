from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

_WEBAUTHN_FLAG_UP = 0x01
_WEBAUTHN_FLAG_UV = 0x04
_WEBAUTHN_FLAG_AT = 0x40
_FIDO_AAGUID_OID = x509.ObjectIdentifier("1.3.6.1.4.1.45724.1.1.4")
_APPLE_ANON_ATT_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")
_ANDROID_KEY_ATT_OID = x509.ObjectIdentifier("1.3.6.1.4.1.11129.2.1.17")
_MAX_X5C_CHAIN_LEN = 8

ALLOWED_CONFIRMATION_METHODS = frozenset({"biometric", "hardware_key"})


def classify_attestation_assurance(
    attestation_format: str,
    hardware_attestation_verified: bool,
) -> dict[str, object]:
    """Honestly classify what an enrolled credential proves without claiming unverified hardware assurance."""
    fmt = (attestation_format or "none").strip().lower()
    hw_verified = bool(hardware_attestation_verified)
    if hw_verified:
        return {
            "attestation_trust_level": "hardware_attested",
            "hardware_assurance_claimed": True,
            "attestation_disclosure": "Authenticator attestation certificate chain verified.",
        }
    if fmt == "packed_self":
        return {
            "attestation_trust_level": "self_attested_key_only",
            "hardware_assurance_claimed": False,
            "attestation_disclosure": (
                "Self-attested packed WebAuthn key (no x5c hardware certificate chain). "
                "Proves possession of the enrolled key with UV=1, not hardware authenticity."
            ),
        }
    if fmt in {"device_key", "mobile_secure_store_exportable"}:
        return {
            "attestation_trust_level": "mobile_secure_store_exportable",
            "hardware_assurance_claimed": False,
            "attestation_disclosure": (
                "Mobile JS-managed Ed25519 key stored in OS SecureStore with biometric prompt gating. "
                "Not a non-exportable StrongBox or Secure Enclave hardware key."
            ),
        }
    return {
        "attestation_trust_level": "unattested_none",
        "hardware_assurance_claimed": False,
        "attestation_disclosure": (
            "WebAuthn fmt='none' credential without authenticator attestation. "
            "Proves possession of the enrolled key with UV=1, not hardware authenticity."
        ),
    }


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Empty base64url value.")
    pad = "=" * ((4 - len(cleaned) % 4) % 4)
    return base64.urlsafe_b64decode(cleaned + pad)


def b64_decode_any(text: str) -> bytes:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Empty base64 value.")
    normalized = cleaned.replace("-", "+").replace("_", "/")
    pad = "=" * ((4 - len(normalized) % 4) % 4)
    return base64.b64decode(normalized + pad)


def canonical_approval_message(
    *,
    challenge_id: str,
    nonce: str,
    owner_id: str,
    run_id: str,
    finding_id: str,
    patch_hash: str,
    channel_id: str,
    expires_at: str,
) -> bytes:
    """Build deterministic canonical bytes binding an approval signature to all security-critical fields."""
    payload = {
        "v": 1,
        "action": "veripr.approve_patch",
        "challenge_id": challenge_id,
        "nonce": nonce,
        "owner_id": owner_id,
        "run_id": run_id,
        "finding_id": finding_id,
        "patch_hash": patch_hash,
        "channel_id": channel_id,
        "expires_at": expires_at,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def approval_challenge_digest_b64url(canonical_msg: bytes) -> str:
    return b64url_encode(hashlib.sha256(canonical_msg).digest())


def _cbor_read_uint(buf: bytes, pos: int, ai: int) -> tuple[int, int]:
    if ai < 24:
        return ai, pos
    if ai == 24:
        if pos + 1 > len(buf):
            raise ValueError("Truncated CBOR uint8.")
        return buf[pos], pos + 1
    if ai == 25:
        if pos + 2 > len(buf):
            raise ValueError("Truncated CBOR uint16.")
        return struct.unpack_from(">H", buf, pos)[0], pos + 2
    if ai == 26:
        if pos + 4 > len(buf):
            raise ValueError("Truncated CBOR uint32.")
        return struct.unpack_from(">I", buf, pos)[0], pos + 4
    if ai == 27:
        if pos + 8 > len(buf):
            raise ValueError("Truncated CBOR uint64.")
        return struct.unpack_from(">Q", buf, pos)[0], pos + 8
    raise ValueError(f"Unsupported CBOR additional info: {ai}")


def _cbor_decode_item(buf: bytes, pos: int = 0, depth: int = 0) -> tuple[Any, int]:
    if depth > 16:
        raise ValueError("CBOR nesting depth exceeded.")
    if pos >= len(buf):
        raise ValueError("Unexpected end of CBOR buffer.")
    initial = buf[pos]
    pos += 1
    major = initial >> 5
    ai = initial & 0x1F
    if major == 0:
        return _cbor_read_uint(buf, pos, ai)
    if major == 1:
        val, pos = _cbor_read_uint(buf, pos, ai)
        return -1 - val, pos
    if major == 2:
        length, pos = _cbor_read_uint(buf, pos, ai)
        if pos + length > len(buf):
            raise ValueError("Truncated CBOR bytes.")
        return buf[pos : pos + length], pos + length
    if major == 3:
        length, pos = _cbor_read_uint(buf, pos, ai)
        if pos + length > len(buf):
            raise ValueError("Truncated CBOR text.")
        return buf[pos : pos + length].decode("utf-8"), pos + length
    if major == 4:
        count, pos = _cbor_read_uint(buf, pos, ai)
        if count > 256:
            raise ValueError("CBOR array too large.")
        arr: list[Any] = []
        for _ in range(count):
            item, pos = _cbor_decode_item(buf, pos, depth + 1)
            arr.append(item)
        return arr, pos
    if major == 5:
        count, pos = _cbor_read_uint(buf, pos, ai)
        if count > 256:
            raise ValueError("CBOR map too large.")
        mapping: dict[Any, Any] = {}
        for _ in range(count):
            k, pos = _cbor_decode_item(buf, pos, depth + 1)
            v, pos = _cbor_decode_item(buf, pos, depth + 1)
            if not isinstance(k, (int, str)):
                raise ValueError("Unsupported CBOR map key type.")
            mapping[k] = v
        return mapping, pos
    if major == 7:
        if ai == 20:
            return False, pos
        if ai == 21:
            return True, pos
        if ai == 22:
            return None, pos
    raise ValueError(f"Unsupported CBOR major={major} ai={ai}")


def cose_key_to_public_key(cose: dict[Any, Any]) -> tuple[Any, str]:
    kty = cose.get(1)
    alg = cose.get(3)
    if kty == 2 and alg == -7 and cose.get(-1) == 1:
        x_bytes = cose.get(-2)
        y_bytes = cose.get(-3)
        if not (isinstance(x_bytes, bytes) and isinstance(y_bytes, bytes) and len(x_bytes) == 32 and len(y_bytes) == 32):
            raise ValueError("Invalid COSE ES256 P-256 coordinates.")
        x = int.from_bytes(x_bytes, "big")
        y = int.from_bytes(y_bytes, "big")
        pub = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        return pub, "ES256"
    if kty == 1 and alg == -8 and cose.get(-1) == 6:
        x_bytes = cose.get(-2)
        if not (isinstance(x_bytes, bytes) and len(x_bytes) == 32):
            raise ValueError("Invalid COSE EdDSA Ed25519 key bytes.")
        pub = ed25519.Ed25519PublicKey.from_public_bytes(x_bytes)
        return pub, "EdDSA"
    if kty == 3 and alg == -257:
        n_bytes = cose.get(-1)
        e_bytes = cose.get(-2)
        if not (isinstance(n_bytes, bytes) and isinstance(e_bytes, bytes)):
            raise ValueError("Invalid COSE RS256 modulus/exponent.")
        n = int.from_bytes(n_bytes, "big")
        e = int.from_bytes(e_bytes, "big")
        pub = rsa.RSAPublicNumbers(e, n).public_key()
        return pub, "RS256"
    raise ValueError(f"Unsupported COSE key parameters: kty={kty!r}, alg={alg!r}")


def _public_key_to_pem(pub: Any) -> str:
    return pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")


def load_public_key_pem(pem_text: str) -> tuple[Any, str]:
    raw = (pem_text or "").strip().encode("ascii")
    pub = serialization.load_pem_public_key(raw)
    if isinstance(pub, ec.EllipticCurvePublicKey) and isinstance(pub.curve, ec.SECP256R1):
        return pub, "ES256"
    if isinstance(pub, ed25519.Ed25519PublicKey):
        return pub, "EdDSA"
    if isinstance(pub, rsa.RSAPublicKey):
        if pub.key_size < 2048:
            raise ValueError("RSA public key must be at least 2048 bits.")
        return pub, "RS256"
    raise ValueError("Unsupported public key type; use P-256 (ES256), Ed25519 (EdDSA), or RSA-2048+ (RS256).")


def _verify_raw_signature(pub: Any, algorithm: str, message: bytes, signature: bytes) -> None:
    if algorithm == "ES256":
        if len(signature) == 64:
            r = int.from_bytes(signature[:32], "big")
            s = int.from_bytes(signature[32:], "big")
            from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

            der_sig = encode_dss_signature(r, s)
            pub.verify(der_sig, message, ec.ECDSA(hashes.SHA256()))
        else:
            pub.verify(signature, message, ec.ECDSA(hashes.SHA256()))
        return
    if algorithm == "EdDSA":
        pub.verify(signature, message)
        return
    if algorithm == "RS256":
        pub.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
        return
    raise ValueError(f"Unsupported signature algorithm: {algorithm!r}")


def _validate_client_data_json(
    client_data_bytes: bytes,
    *,
    expected_type: str,
    expected_challenge_b64url: str,
    allowed_origins: set[str] | None,
) -> dict[str, Any]:
    try:
        client_data = json.loads(client_data_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid WebAuthn clientDataJSON: {exc}") from exc
    if not isinstance(client_data, dict):
        raise ValueError("WebAuthn clientDataJSON must be an object.")
    if client_data.get("type") != expected_type:
        raise ValueError(f"WebAuthn clientDataJSON.type must be {expected_type!r}.")
    if client_data.get("challenge") != expected_challenge_b64url:
        raise ValueError("WebAuthn challenge mismatch.")
    if client_data.get("crossOrigin") is True:
        raise ValueError("WebAuthn cross-origin responses are rejected.")
    origin = str(client_data.get("origin") or "").strip().lower().rstrip("/")
    if not origin:
        raise ValueError("WebAuthn clientDataJSON missing origin.")
    if allowed_origins is not None:
        normalized = {o.strip().lower().rstrip("/") for o in allowed_origins if o.strip()}
        if normalized and origin not in normalized:
            raise ValueError(f"WebAuthn origin {origin!r} is not allowed for this RP.")
    return client_data


def _parse_auth_data(auth_data: bytes, *, expected_rp_id: str, require_at: bool = False) -> tuple[int, int, bytes, int]:
    if len(auth_data) < 37:
        raise ValueError("WebAuthn authenticatorData too short.")
    rp_id_hash = auth_data[:32]
    expected_hash = hashlib.sha256(expected_rp_id.encode("utf-8")).digest()
    if rp_id_hash != expected_hash:
        raise ValueError("WebAuthn rpIdHash mismatch.")
    flags = auth_data[32]
    if not (flags & _WEBAUTHN_FLAG_UP):
        raise ValueError("WebAuthn user-presence (UP) flag is not set.")
    if not (flags & _WEBAUTHN_FLAG_UV):
        raise ValueError("WebAuthn user-verification (UV) flag is required for step-up patch approval.")
    sign_count = struct.unpack_from(">I", auth_data, 33)[0]
    if require_at and not (flags & _WEBAUTHN_FLAG_AT):
        raise ValueError("WebAuthn registration missing attested credential data (AT flag).")
    return flags, sign_count, auth_data[37:], 37


def load_trusted_attestation_roots(roots_pem_or_path: str = "") -> list[x509.Certificate]:
    """Load trusted X.509 attestation root CAs from an argument or VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM (PEM text or file path)."""
    raw = (roots_pem_or_path or os.getenv("VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM") or "").strip()
    if not raw:
        return []
    pem_bytes: bytes
    if "-----BEGIN CERTIFICATE-----" in raw:
        pem_bytes = raw.encode("utf-8")
    else:
        p = Path(raw)
        if not p.is_file():
            raise ValueError(f"Trusted WebAuthn attestation roots file not found: {raw}")
        pem_bytes = p.read_bytes()
    certs = x509.load_pem_x509_certificates(pem_bytes)
    if not certs:
        raise ValueError("No valid X.509 certificates found in trusted attestation roots.")
    return certs


def load_attestation_crls(crls_pem_or_path: str = "") -> list[x509.CertificateRevocationList]:
    """Load optional X.509 CRLs from an argument or VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM (PEM text or file path)."""
    raw = (crls_pem_or_path or os.getenv("VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM") or "").strip()
    if not raw:
        return []
    if "-----BEGIN X509 CRL-----" in raw:
        pem_text = raw
    else:
        p = Path(raw)
        if not p.is_file():
            raise ValueError(f"WebAuthn attestation CRL file not found: {raw}")
        pem_text = p.read_text(encoding="utf-8")
    crls: list[x509.CertificateRevocationList] = []
    marker = "-----END X509 CRL-----"
    for chunk in pem_text.split(marker):
        if "-----BEGIN X509 CRL-----" not in chunk:
            continue
        start = chunk.index("-----BEGIN X509 CRL-----")
        block = (chunk[start:] + marker + "\n").encode("utf-8")
        crls.append(x509.load_pem_x509_crl(block))
    if not crls:
        raise ValueError("No valid X.509 CRL blocks found in configured attestation CRL input.")
    return crls


def _cert_is_ca(cert: x509.Certificate) -> bool:
    try:
        bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        return bool(bc.ca)
    except x509.ExtensionNotFound:
        return False


def _der_read_tlv(buf: bytes, pos: int) -> tuple[int, bytes, int]:
    """Strictly parse a single definite-length ASN.1 DER TLV."""
    if pos + 2 > len(buf):
        raise ValueError("Truncated ASN.1 DER TLV header.")
    tag = buf[pos]
    length_byte = buf[pos + 1]
    idx = pos + 2
    if length_byte & 0x80:
        num_len_bytes = length_byte & 0x7F
        if num_len_bytes == 0 or num_len_bytes > 4 or idx + num_len_bytes > len(buf):
            raise ValueError("Invalid or indefinite ASN.1 DER length.")
        length = int.from_bytes(buf[idx : idx + num_len_bytes], "big")
        idx += num_len_bytes
    else:
        length = length_byte
    end = idx + length
    if end > len(buf):
        raise ValueError("Truncated ASN.1 DER TLV value.")
    return tag, buf[idx:end], end


def _verify_x5c_chain(
    x5c_raw: Any,
    trusted_roots: list[x509.Certificate],
    *,
    fmt_label: str,
    max_len: int = _MAX_X5C_CHAIN_LEN,
    crls: list[x509.CertificateRevocationList] | None = None,
) -> tuple[x509.Certificate, list[x509.Certificate]]:
    """Verify an X.509 attestation certificate chain against configured trusted root CAs."""
    if not trusted_roots:
        raise ValueError(
            f"WebAuthn {fmt_label} x5c attestation requires VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM to be configured."
        )
    if not isinstance(x5c_raw, list) or not (1 <= len(x5c_raw) <= max_len):
        raise ValueError(f"WebAuthn {fmt_label} x5c must be a non-empty list of 1..{max_len} DER certificate(s).")

    now = datetime.now(timezone.utc)
    chain: list[x509.Certificate] = []
    for item in x5c_raw:
        if not isinstance(item, bytes) or not item:
            raise ValueError(f"Each entry in {fmt_label} x5c must be non-empty DER bytes.")
        try:
            cert = x509.load_der_x509_certificate(item)
        except Exception as exc:
            raise ValueError(f"Invalid DER certificate in {fmt_label} x5c: {exc}") from exc
        if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
            raise ValueError(f"Certificate in WebAuthn {fmt_label} x5c chain is expired or not yet valid.")
        chain.append(cert)

    leaf = chain[0]
    if _cert_is_ca(leaf):
        raise ValueError(f"WebAuthn {fmt_label} attestation leaf certificate must not have BasicConstraints ca=True.")

    for inter in chain[1:]:
        if not _cert_is_ca(inter):
            raise ValueError(f"Intermediate certificate in {fmt_label} x5c chain must have BasicConstraints ca=True.")

    root_fps = {r.fingerprint(hashes.SHA256()) for r in trusted_roots}
    if leaf.fingerprint(hashes.SHA256()) in root_fps:
        raise ValueError(f"WebAuthn {fmt_label} attestation leaf certificate cannot be a root CA certificate.")

    for idx in range(len(chain) - 1):
        try:
            chain[idx].verify_directly_issued_by(chain[idx + 1])
        except Exception as exc:
            raise ValueError(f"WebAuthn {fmt_label} x5c chain signature invalid at depth {idx}: {exc}") from exc

    top = chain[-1]
    anchored_root: x509.Certificate | None = None
    for root in trusted_roots:
        if not _cert_is_ca(root):
            continue
        if not (root.not_valid_before_utc <= now <= root.not_valid_after_utc):
            continue
        try:
            top.verify_directly_issued_by(root)
            anchored_root = root
            break
        except Exception:
            continue
    if anchored_root is None:
        raise ValueError(f"WebAuthn {fmt_label} x5c chain does not terminate in a valid configured trusted root CA.")

    active_crls = load_attestation_crls() if crls is None else crls
    if active_crls:
        for idx, cert in enumerate(chain):
            issuer = chain[idx + 1] if idx < len(chain) - 1 else anchored_root
            for crl in active_crls:
                if crl.issuer != issuer.subject:
                    continue
                if not crl.is_signature_valid(issuer.public_key()):
                    continue
                if crl.get_revoked_certificate_by_serial_number(cert.serial_number) is not None:
                    raise ValueError(f"Certificate in WebAuthn {fmt_label} x5c chain is revoked by issuer CRL.")

    return leaf, chain


def _verify_packed_x5c_attestation(
    *,
    x5c_raw: Any,
    stmt_alg: Any,
    stmt_sig: Any,
    auth_data: bytes,
    client_data_bytes: bytes,
    aaguid_bytes: bytes,
    trusted_roots: list[x509.Certificate],
    crls: list[x509.CertificateRevocationList] | None = None,
) -> tuple[str, str]:
    """Verify a WebAuthn packed x5c X.509 attestation chain against configured trusted root CAs."""
    if not isinstance(stmt_sig, bytes) or not stmt_sig:
        raise ValueError("Invalid packed x5c attestation signature.")
    leaf, _ = _verify_x5c_chain(x5c_raw, trusted_roots, fmt_label="packed", crls=crls)

    try:
        aaguid_ext = leaf.extensions.get_extension_for_oid(_FIDO_AAGUID_OID).value
        ext_bytes = getattr(aaguid_ext, "value", b"")
        expected_der = b"\x04\x10" + aaguid_bytes
        if ext_bytes != expected_der:
            raise ValueError("WebAuthn attestation leaf AAGUID extension does not match authenticatorData AAGUID.")
    except x509.ExtensionNotFound:
        pass

    leaf_pub = leaf.public_key()
    alg_map: dict[int, str] = {-7: "ES256", -8: "EdDSA", -257: "RS256"}
    eff_alg = alg_map.get(int(stmt_alg)) if isinstance(stmt_alg, int) else None
    if eff_alg is None:
        raise ValueError(f"Unsupported packed x5c attestation alg: {stmt_alg!r}.")
    if eff_alg == "ES256" and not (isinstance(leaf_pub, ec.EllipticCurvePublicKey) and isinstance(leaf_pub.curve, ec.SECP256R1)):
        raise ValueError("Attestation leaf key type does not match alg ES256.")
    if eff_alg == "EdDSA" and not isinstance(leaf_pub, ed25519.Ed25519PublicKey):
        raise ValueError("Attestation leaf key type does not match alg EdDSA.")
    if eff_alg == "RS256" and not isinstance(leaf_pub, rsa.RSAPublicKey):
        raise ValueError("Attestation leaf key type does not match alg RS256.")

    signed_data = auth_data + hashlib.sha256(client_data_bytes).digest()
    try:
        _verify_raw_signature(leaf_pub, eff_alg, signed_data, stmt_sig)
    except InvalidSignature as exc:
        raise ValueError("Invalid packed x5c attestation signature.") from exc

    aaguid_str = str(uuid.UUID(bytes=aaguid_bytes)) if len(aaguid_bytes) == 16 else ""
    return "packed_x5c", aaguid_str


def _verify_fido_u2f_attestation(
    *,
    x5c_raw: Any,
    stmt_sig: Any,
    auth_data: bytes,
    client_data_bytes: bytes,
    cred_id_bytes: bytes,
    cose_key: dict[Any, Any],
    alg: str,
    trusted_roots: list[x509.Certificate],
    crls: list[x509.CertificateRevocationList] | None = None,
) -> str:
    """Verify a W3C WebAuthn fido-u2f attestation statement against configured trusted root CAs."""
    if not isinstance(stmt_sig, bytes) or not stmt_sig:
        raise ValueError("Invalid fido-u2f attestation signature.")
    if alg != "ES256":
        raise ValueError(f"WebAuthn fido-u2f requires ES256 P-256 credential key (got {alg!r}).")
    x_bytes = cose_key.get(-2)
    y_bytes = cose_key.get(-3)
    if not (isinstance(x_bytes, bytes) and isinstance(y_bytes, bytes) and len(x_bytes) == 32 and len(y_bytes) == 32):
        raise ValueError("WebAuthn fido-u2f requires 32-byte COSE P-256 x and y coordinates.")

    leaf, _ = _verify_x5c_chain(x5c_raw, trusted_roots, fmt_label="fido-u2f", max_len=1, crls=crls)
    leaf_pub = leaf.public_key()
    if not (isinstance(leaf_pub, ec.EllipticCurvePublicKey) and isinstance(leaf_pub.curve, ec.SECP256R1)):
        raise ValueError("WebAuthn fido-u2f attestation leaf certificate must use P-256 (ES256).")

    public_key_u2f = b"\x04" + x_bytes + y_bytes
    verification_data = (
        b"\x00"
        + auth_data[:32]
        + hashlib.sha256(client_data_bytes).digest()
        + cred_id_bytes
        + public_key_u2f
    )
    try:
        _verify_raw_signature(leaf_pub, "ES256", verification_data, stmt_sig)
    except InvalidSignature as exc:
        raise ValueError("Invalid fido-u2f attestation signature.") from exc
    return "fido_u2f"


def _extract_apple_nonce_from_cert(leaf: x509.Certificate) -> bytes:
    """Strictly decode Apple anonymous attestation nonce extension (OID 1.2.840.113635.100.8.2)."""
    try:
        ext_val = leaf.extensions.get_extension_for_oid(_APPLE_ANON_ATT_OID).value
    except x509.ExtensionNotFound as exc:
        raise ValueError("Apple attestation leaf certificate missing required nonce extension (1.2.840.113635.100.8.2).") from exc
    raw = getattr(ext_val, "value", b"")
    if not isinstance(raw, bytes) or not raw:
        raise ValueError("Apple attestation nonce extension has empty value.")

    seq_tag, seq_body, seq_end = _der_read_tlv(raw, 0)
    if seq_tag != 0x30 or seq_end != len(raw):
        raise ValueError("Apple attestation nonce extension must be an ASN.1 SEQUENCE.")
    ctx_tag, ctx_body, ctx_end = _der_read_tlv(seq_body, 0)
    if ctx_tag != 0xA1 or ctx_end != len(seq_body):
        raise ValueError("Apple attestation nonce extension must contain context tag [1].")
    oct_tag, nonce_bytes, oct_end = _der_read_tlv(ctx_body, 0)
    if oct_tag != 0x04 or oct_end != len(ctx_body) or len(nonce_bytes) != 32:
        raise ValueError("Apple attestation nonce must be a 32-byte OCTET STRING.")
    return nonce_bytes


def _der_read_tlv_full(buf: bytes, pos: int) -> tuple[int, bool, int, bytes, int]:
    """Strictly parse a definite-length ASN.1 DER TLV supporting high-tag-number form (e.g. [600], [702])."""
    if pos + 2 > len(buf):
        raise ValueError("Truncated ASN.1 DER TLV header.")
    first = buf[pos]
    tag_class = first & 0xC0
    constructed = bool(first & 0x20)
    idx = pos + 1
    low = first & 0x1F
    if low == 0x1F:
        tag_num = 0
        count = 0
        while True:
            if idx >= len(buf) or count >= 4:
                raise ValueError("Invalid or truncated ASN.1 DER high tag number.")
            b = buf[idx]
            idx += 1
            if count == 0 and b == 0x80:
                raise ValueError("Non-minimal ASN.1 DER high tag encoding.")
            tag_num = (tag_num << 7) | (b & 0x7F)
            count += 1
            if not (b & 0x80):
                break
    else:
        tag_num = low
    if idx >= len(buf):
        raise ValueError("Truncated ASN.1 DER length.")
    length_byte = buf[idx]
    idx += 1
    if length_byte & 0x80:
        num_len_bytes = length_byte & 0x7F
        if num_len_bytes == 0 or num_len_bytes > 4 or idx + num_len_bytes > len(buf):
            raise ValueError("Invalid or indefinite ASN.1 DER length.")
        length = int.from_bytes(buf[idx : idx + num_len_bytes], "big")
        idx += num_len_bytes
    else:
        length = length_byte
    end = idx + length
    if end > len(buf):
        raise ValueError("Truncated ASN.1 DER TLV value.")
    return tag_class, constructed, tag_num, buf[idx:end], end


def _der_read_int(raw: bytes, *, expected_tag: int = 0x02) -> int:
    tag, val, end = _der_read_tlv(raw, 0)
    if tag != expected_tag or end != len(raw) or not val:
        raise ValueError(f"Expected ASN.1 tag 0x{expected_tag:02x} integer value.")
    return int.from_bytes(val, "big", signed=True)


def _der_read_int_set(raw: bytes) -> set[int]:
    tag, body, end = _der_read_tlv(raw, 0)
    if tag != 0x31 or end != len(raw):
        raise ValueError("Expected ASN.1 SET OF INTEGER.")
    values: set[int] = set()
    pos = 0
    while pos < len(body):
        itag, ival, pos = _der_read_tlv(body, pos)
        if itag != 0x02 or not ival:
            raise ValueError("Malformed INTEGER inside ASN.1 SET.")
        values.add(int.from_bytes(ival, "big", signed=True))
    return values


def _parse_android_auth_list(seq_body: bytes) -> dict[int, bytes]:
    tags: dict[int, bytes] = {}
    pos = 0
    while pos < len(seq_body):
        tag_class, constructed, tag_num, val, pos = _der_read_tlv_full(seq_body, pos)
        if tag_class != 0x80 or not constructed:
            raise ValueError("Android KeyDescription AuthorizationList entry must be explicit context-specific.")
        tags[tag_num] = val
    return tags


def _extract_android_key_attestation_fields(leaf: x509.Certificate) -> tuple[bytes, dict[int, bytes], dict[int, bytes]]:
    """Strictly parse Android Key Attestation KeyDescription (OID 1.3.6.1.4.1.11129.2.1.17)."""
    try:
        ext_val = leaf.extensions.get_extension_for_oid(_ANDROID_KEY_ATT_OID).value
    except x509.ExtensionNotFound as exc:
        raise ValueError("Android Key Attestation leaf certificate missing OID 1.3.6.1.4.1.11129.2.1.17.") from exc
    raw = getattr(ext_val, "value", b"")
    if not isinstance(raw, bytes) or not raw:
        raise ValueError("Android Key Attestation extension has empty value.")

    seq_cls, seq_cons, seq_num, seq_body, seq_end = _der_read_tlv_full(raw, 0)
    if seq_cls != 0x00 or not seq_cons or seq_num != 0x10 or seq_end != len(raw):
        raise ValueError("Android KeyDescription must be an ASN.1 SEQUENCE.")

    pos = 0
    # attestationVersion (INT), attestationSecurityLevel (ENUM), keymasterVersion (INT), keymasterSecurityLevel (ENUM)
    for expected_tag in (0x02, 0x0A, 0x02, 0x0A):
        t, _, pos = _der_read_tlv(seq_body, pos)
        if t != expected_tag:
            raise ValueError(f"Malformed Android KeyDescription header (expected tag 0x{expected_tag:02x}).")
    # attestationChallenge (OCTET STRING)
    ch_tag, att_challenge, pos = _der_read_tlv(seq_body, pos)
    if ch_tag != 0x04:
        raise ValueError("Android KeyDescription attestationChallenge must be an OCTET STRING.")
    # uniqueId (OCTET STRING)
    uid_tag, _, pos = _der_read_tlv(seq_body, pos)
    if uid_tag != 0x04:
        raise ValueError("Android KeyDescription uniqueId must be an OCTET STRING.")
    # softwareEnforced (SEQUENCE), teeEnforced (SEQUENCE)
    sw_cls, sw_cons, sw_num, sw_body, pos = _der_read_tlv_full(seq_body, pos)
    if sw_cls != 0x00 or not sw_cons or sw_num != 0x10:
        raise ValueError("Android KeyDescription softwareEnforced must be a SEQUENCE.")
    tee_cls, tee_cons, tee_num, tee_body, pos = _der_read_tlv_full(seq_body, pos)
    if tee_cls != 0x00 or not tee_cons or tee_num != 0x10 or pos != len(seq_body):
        raise ValueError("Android KeyDescription teeEnforced must be a SEQUENCE.")

    return att_challenge, _parse_android_auth_list(sw_body), _parse_android_auth_list(tee_body)


def _verify_android_key_attestation(
    *,
    x5c_raw: Any,
    stmt_alg: Any,
    stmt_sig: Any,
    auth_data: bytes,
    client_data_bytes: bytes,
    pub: Any,
    alg: str,
    trusted_roots: list[x509.Certificate],
    crls: list[x509.CertificateRevocationList] | None = None,
) -> str:
    """Verify a W3C WebAuthn android-key attestation statement against configured trusted root CAs."""
    if not isinstance(stmt_sig, bytes) or not stmt_sig:
        raise ValueError("Invalid android-key attestation signature.")
    expected_cose_alg = {"ES256": -7, "EdDSA": -8, "RS256": -257}.get(alg)
    if stmt_alg != expected_cose_alg:
        raise ValueError(f"Android key attestation alg {stmt_alg!r} does not match credential alg {alg!r}.")

    leaf, _ = _verify_x5c_chain(x5c_raw, trusted_roots, fmt_label="android-key", crls=crls)
    if _public_key_to_pem(leaf.public_key()) != _public_key_to_pem(pub):
        raise ValueError("Android key attestation leaf certificate public key does not match attested credential key.")

    client_data_hash = hashlib.sha256(client_data_bytes).digest()
    signed_data = auth_data + client_data_hash
    try:
        _verify_raw_signature(leaf.public_key(), alg, signed_data, stmt_sig)
    except InvalidSignature as exc:
        raise ValueError("Invalid android-key attestation signature.") from exc

    att_challenge, sw_tags, tee_tags = _extract_android_key_attestation_fields(leaf)
    if not hmac.compare_digest(att_challenge, client_data_hash):
        raise ValueError("Android key attestationChallenge mismatch against clientDataHash.")
    if 600 in sw_tags or 600 in tee_tags:
        raise ValueError("Android key attestation rejected: allApplications tag [600] must not be set.")
    if 702 not in tee_tags or _der_read_int(tee_tags[702]) != 0:
        raise ValueError("Android key attestation rejected: teeEnforced origin [702] must be KM_ORIGIN_GENERATED (0).")
    if 1 not in tee_tags or 2 not in _der_read_int_set(tee_tags[1]):
        raise ValueError("Android key attestation rejected: teeEnforced purpose [1] must include KM_PURPOSE_SIGN (2).")
    return "android_key_x5c"


def _verify_apple_attestation(
    *,
    x5c_raw: Any,
    auth_data: bytes,
    client_data_bytes: bytes,
    pub: Any,
    trusted_roots: list[x509.Certificate],
    crls: list[x509.CertificateRevocationList] | None = None,
) -> str:
    """Verify a W3C WebAuthn apple anonymous attestation statement against configured trusted root CAs."""
    leaf, _ = _verify_x5c_chain(x5c_raw, trusted_roots, fmt_label="apple", crls=crls)
    cert_nonce = _extract_apple_nonce_from_cert(leaf)
    expected_nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data_bytes).digest()).digest()
    if not hmac.compare_digest(cert_nonce, expected_nonce):
        raise ValueError("Apple attestation nonce mismatch against authData and clientDataHash.")
    if _public_key_to_pem(leaf.public_key()) != _public_key_to_pem(pub):
        raise ValueError("Apple attestation leaf certificate public key does not match attested credential key.")
    return "apple_x5c"


def verify_webauthn_registration(
    *,
    client_data_json_b64: str,
    expected_challenge_b64url: str,
    expected_rp_id: str,
    allowed_origins: set[str] | None,
    attestation_object_b64: str,
    credential_id_b64: str = "",
    trusted_roots_pem: str = "",
    attestation_crls_pem: str = "",
    require_hardware_attestation: bool = False,
) -> dict[str, Any]:
    """
    Validate a WebAuthn registration response strictly from attestationObject.
    Requires UP=1, UV=1, AT=1, exact rpIdHash, allowed origin, crossOrigin!=true,
    strict CBOR (no trailing bytes), and consistent credential ID/COSE key.

    Verifies `fmt: "packed"` with `x5c` against trusted root CAs when configured
    (setting `hardware_attestation_verified=True` only on full chain + signature
    verification). Honestly reports `hardware_attestation_verified=False` for
    `fmt: "none"` and self-attested `fmt: "packed"`.
    """
    if not (attestation_object_b64 or "").strip():
        raise ValueError("WebAuthn registration requires attestation_object_b64; caller-supplied public keys are forbidden.")
    client_data_bytes = b64_decode_any(client_data_json_b64)
    _validate_client_data_json(
        client_data_bytes,
        expected_type="webauthn.create",
        expected_challenge_b64url=expected_challenge_b64url,
        allowed_origins=allowed_origins,
    )

    att_bytes = b64_decode_any(attestation_object_b64)
    att_obj, att_end = _cbor_decode_item(att_bytes, 0)
    if att_end != len(att_bytes):
        raise ValueError("WebAuthn attestationObject contains unexpected trailing bytes.")
    if not isinstance(att_obj, dict) or not isinstance(att_obj.get("authData"), bytes):
        raise ValueError("Invalid WebAuthn attestationObject.")
    fmt = att_obj.get("fmt")
    att_stmt = att_obj.get("attStmt")
    if not isinstance(fmt, str) or not isinstance(att_stmt, dict):
        raise ValueError("Invalid WebAuthn attestation fmt or attStmt.")

    auth_data = att_obj["authData"]
    _, sign_count, rest, _ = _parse_auth_data(auth_data, expected_rp_id=expected_rp_id, require_at=True)
    if len(rest) < 18:
        raise ValueError("Truncated attested credential data.")
    cred_id_len = struct.unpack_from(">H", rest, 16)[0]
    if cred_id_len < 1 or cred_id_len > 1023:
        raise ValueError(f"Invalid WebAuthn credential ID length: {cred_id_len}.")
    cred_id_end = 18 + cred_id_len
    if cred_id_end >= len(rest):
        raise ValueError("Truncated WebAuthn credential ID.")
    cred_id_bytes = rest[18:cred_id_end]
    cose_bytes = rest[cred_id_end:]
    cose_key, cose_end = _cbor_decode_item(cose_bytes, 0)
    if cose_end != len(cose_bytes):
        raise ValueError("WebAuthn attested credential key contains unexpected trailing bytes.")
    if not isinstance(cose_key, dict):
        raise ValueError("Invalid COSE public key in attestationObject.")
    pub, alg = cose_key_to_public_key(cose_key)

    aaguid_bytes = rest[:16]
    hw_attested = False
    aaguid_str = str(uuid.UUID(bytes=aaguid_bytes))
    if fmt == "none":
        if att_stmt:
            raise ValueError("WebAuthn fmt='none' must have an empty attStmt.")
        attestation_format = "none"
    elif fmt == "packed":
        if "ecdaaKeyId" in att_stmt:
            raise ValueError("WebAuthn packed ecdaaKeyId attestation is not supported.")
        if "x5c" in att_stmt:
            trusted_roots = load_trusted_attestation_roots(trusted_roots_pem)
            crls = load_attestation_crls(attestation_crls_pem)
            attestation_format, aaguid_str = _verify_packed_x5c_attestation(
                x5c_raw=att_stmt.get("x5c"),
                stmt_alg=att_stmt.get("alg"),
                stmt_sig=att_stmt.get("sig"),
                auth_data=auth_data,
                client_data_bytes=client_data_bytes,
                aaguid_bytes=aaguid_bytes,
                trusted_roots=trusted_roots,
                crls=crls,
            )
            hw_attested = True
        else:
            stmt_alg = att_stmt.get("alg")
            stmt_sig = att_stmt.get("sig")
            expected_cose_alg = {"ES256": -7, "EdDSA": -8, "RS256": -257}.get(alg)
            if stmt_alg != expected_cose_alg or not isinstance(stmt_sig, bytes) or not stmt_sig:
                raise ValueError("Invalid packed self-attestation statement alg or sig.")
            signed_data = auth_data + hashlib.sha256(client_data_bytes).digest()
            try:
                _verify_raw_signature(pub, alg, signed_data, stmt_sig)
            except InvalidSignature as exc:
                raise ValueError("Invalid packed self-attestation signature.") from exc
            attestation_format = "packed_self"
    elif fmt == "fido-u2f":
        trusted_roots = load_trusted_attestation_roots(trusted_roots_pem)
        crls = load_attestation_crls(attestation_crls_pem)
        attestation_format = _verify_fido_u2f_attestation(
            x5c_raw=att_stmt.get("x5c"),
            stmt_sig=att_stmt.get("sig"),
            auth_data=auth_data,
            client_data_bytes=client_data_bytes,
            cred_id_bytes=cred_id_bytes,
            cose_key=cose_key,
            alg=alg,
            trusted_roots=trusted_roots,
            crls=crls,
        )
        hw_attested = True
    elif fmt == "apple":
        trusted_roots = load_trusted_attestation_roots(trusted_roots_pem)
        crls = load_attestation_crls(attestation_crls_pem)
        attestation_format = _verify_apple_attestation(
            x5c_raw=att_stmt.get("x5c"),
            auth_data=auth_data,
            client_data_bytes=client_data_bytes,
            pub=pub,
            trusted_roots=trusted_roots,
            crls=crls,
        )
        hw_attested = True
    elif fmt == "android-key":
        trusted_roots = load_trusted_attestation_roots(trusted_roots_pem)
        crls = load_attestation_crls(attestation_crls_pem)
        attestation_format = _verify_android_key_attestation(
            x5c_raw=att_stmt.get("x5c"),
            stmt_alg=att_stmt.get("alg"),
            stmt_sig=att_stmt.get("sig"),
            auth_data=auth_data,
            client_data_bytes=client_data_bytes,
            pub=pub,
            alg=alg,
            trusted_roots=trusted_roots,
            crls=crls,
        )
        hw_attested = True
    else:
        raise ValueError(f"Unsupported WebAuthn attestation format: {fmt!r}.")

    must_have_hw = bool(require_hardware_attestation) or os.getenv("VERIPR_WEBAUTHN_REQUIRE_HARDWARE_ATTESTATION") == "1"
    if must_have_hw and not hw_attested:
        raise ValueError(
            "Hardware-attested WebAuthn credential (packed x5c, fido-u2f, apple x5c, or android-key x5c anchored to trusted root CAs) is required by policy."
        )

    out_cred_id = b64url_encode(cred_id_bytes)
    if credential_id_b64.strip():
        supplied = b64url_encode(b64_decode_any(credential_id_b64))
        if supplied != out_cred_id:
            raise ValueError("WebAuthn credential_id mismatch against attestationObject.")
    assurance = classify_attestation_assurance(attestation_format, hw_attested)
    return {
        "credential_id": out_cred_id,
        "public_key_pem": _public_key_to_pem(pub),
        "algorithm": alg,
        "sign_count": sign_count,
        "rp_id": expected_rp_id,
        "aaguid": aaguid_str,
        "attestation_format": attestation_format,
        "hardware_attestation_verified": hw_attested,
        **assurance,
    }


def verify_webauthn_assertion(
    *,
    canonical_msg: bytes,
    expected_rp_id: str,
    allowed_origins: set[str] | None,
    public_key_pem: str,
    algorithm: str,
    stored_sign_count: int,
    authenticator_data_b64: str,
    client_data_json_b64: str,
    signature_b64: str,
) -> int:
    """Verify WebAuthn assertion with UP=1, UV=1, RP hash, origin, monotonic sign_count, and signature."""
    client_data_bytes = b64_decode_any(client_data_json_b64)
    expected_challenge = approval_challenge_digest_b64url(canonical_msg)
    _validate_client_data_json(
        client_data_bytes,
        expected_type="webauthn.get",
        expected_challenge_b64url=expected_challenge,
        allowed_origins=allowed_origins,
    )
    auth_data = b64_decode_any(authenticator_data_b64)
    _, new_sign_count, _, _ = _parse_auth_data(auth_data, expected_rp_id=expected_rp_id, require_at=False)
    if stored_sign_count > 0 and new_sign_count <= stored_sign_count:
        raise ValueError("WebAuthn sign_count regression detected (possible cloned authenticator).")
    pub, detected_alg = load_public_key_pem(public_key_pem)
    eff_alg = algorithm or detected_alg
    if eff_alg != detected_alg:
        raise ValueError(f"Stored WebAuthn algorithm {eff_alg!r} does not match key {detected_alg!r}.")
    signed_data = auth_data + hashlib.sha256(client_data_bytes).digest()
    signature = b64_decode_any(signature_b64)
    try:
        _verify_raw_signature(pub, eff_alg, signed_data, signature)
    except InvalidSignature as exc:
        raise ValueError("Invalid WebAuthn assertion signature.") from exc
    return new_sign_count


def verify_device_key_proof(
    *,
    canonical_msg: bytes,
    public_key_pem: str,
    algorithm: str,
    signature_b64: str,
    user_presence_confirmed: bool,
    confirmation_method: str,
    require_biometric: bool,
) -> None:
    """Verify a desktop/mobile hardware/biometric-gated approval signature over canonical_msg."""
    if not user_presence_confirmed:
        raise ValueError("Explicit user-presence confirmation is required before signing approval.")
    method = (confirmation_method or "").strip().lower()
    if method not in ALLOWED_CONFIRMATION_METHODS:
        raise ValueError(f"Unsupported confirmation_method {confirmation_method!r}.")
    if require_biometric and method != "biometric":
        raise ValueError("Biometric confirmation is required to unlock this device approval key.")
    pub, detected_alg = load_public_key_pem(public_key_pem)
    eff_alg = algorithm or detected_alg
    if eff_alg != detected_alg:
        raise ValueError(f"Stored device key algorithm {eff_alg!r} does not match key {detected_alg!r}.")
    signature = b64_decode_any(signature_b64)
    try:
        _verify_raw_signature(pub, eff_alg, canonical_msg, signature)
    except InvalidSignature as exc:
        raise ValueError("Invalid device-key approval signature.") from exc


def generate_p256_keypair_pem() -> tuple[str, str]:
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_pem = _public_key_to_pem(priv.public_key())
    return priv_pem, pub_pem


def sign_device_key_payload(private_key_pem: str, canonical_msg: bytes) -> str:
    priv = serialization.load_pem_private_key(private_key_pem.encode("ascii"), password=None)
    if isinstance(priv, ec.EllipticCurvePrivateKey):
        sig = priv.sign(canonical_msg, ec.ECDSA(hashes.SHA256()))
        return b64url_encode(sig)
    if isinstance(priv, ed25519.Ed25519PrivateKey):
        sig = priv.sign(canonical_msg)
        return b64url_encode(sig)
    if isinstance(priv, rsa.RSAPrivateKey):
        sig = priv.sign(canonical_msg, padding.PKCS1v15(), hashes.SHA256())
        return b64url_encode(sig)
    raise ValueError("Unsupported private key type for signing.")
