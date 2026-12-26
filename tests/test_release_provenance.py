from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from scripts.generate_release_provenance import (
    generate_provenance,
    normalize_zip_timestamps,
    verify_provenance_against_checksums,
)


def test_provenance_schema_checksums_and_honest_signing_status(tmp_path: Path) -> None:
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir()
    exe_file = art_dir / "VeriPR_0.3.1_x64-setup.exe"
    exe_file.write_bytes(b"MZ-fake-installer")
    apk_file = art_dir / "veripr-mobile-0.3.1-android-debug.apk"
    apk_file.write_bytes(b"PK-fake-debug-apk")
    vsix_file = art_dir / "veripr-vscode-0.3.1.vsix"
    with zipfile.ZipFile(vsix_file, "w") as zf:
        zf.writestr("b.txt", "beta")
        zf.writestr("a.txt", "alpha")

    out_json = art_dir / "veripr-build-provenance.json"
    doc = generate_provenance(
        art_dir,
        output_path=out_json,
        repository="Aryanxp1/veripr",
        ref="refs/tags/v0.3.1",
        workflow_run_id="12345",
        normalize_zips=True,
    )
    assert out_json.is_file()
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded["_type"] == "https://in-toto.io/Statement/v1"
    assert loaded["predicateType"] == "https://slsa.dev/provenance/v1"
    assert len(loaded["subject"]) == 3
    ext = loaded["predicate"]["buildDefinition"]["externalParameters"]
    assert "git_dirty" in ext
    assert "pyproject.toml" in ext["build_inputs_sha256"]

    by_name = {a["name"]: a for a in loaded["predicate"]["veriprArtifacts"]}
    assert by_name["VeriPR_0.3.1_x64-setup.exe"]["signing_status"] == "unsigned"
    assert by_name["VeriPR_0.3.1_x64-setup.exe"]["verified_signature"] is False
    assert by_name["veripr-mobile-0.3.1-android-debug.apk"]["signing_status"] == "debug-signed"
    assert by_name["veripr-vscode-0.3.1.vsix"]["signing_status"] == "unsigned"
    assert by_name["VeriPR_0.3.1_x64-setup.exe"]["sha256"] == hashlib.sha256(b"MZ-fake-installer").hexdigest()

    # Checksum parity verification passes on exact match and catches tampering
    sums_path = art_dir / "SHA256SUMS.txt"
    lines = [f"{s['digest']['sha256']}  {s['name']}" for s in loaded["subject"]]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, _ = verify_provenance_against_checksums(out_json, sums_path)
    assert ok is True

    sums_path.write_text("\n".join(lines).replace(by_name["VeriPR_0.3.1_x64-setup.exe"]["sha256"], "0" * 64) + "\n", encoding="utf-8")
    bad_ok, bad_msg = verify_provenance_against_checksums(out_json, sums_path)
    assert bad_ok is False
    assert "mismatch" in bad_msg.lower()

    # Deterministic zip normalization: identical content produces identical SHA-256 regardless of write order
    z1 = tmp_path / "z1.zip"
    z2 = tmp_path / "z2.zip"
    with zipfile.ZipFile(z1, "w") as zf:
        zf.writestr("z.txt", "last")
        zf.writestr("a.txt", "first")
    with zipfile.ZipFile(z2, "w") as zf:
        zf.writestr("a.txt", "first")
        zf.writestr("z.txt", "last")
    normalize_zip_timestamps(z1, epoch=1735689600)
    normalize_zip_timestamps(z2, epoch=1735689600)
    assert z1.read_bytes() == z2.read_bytes()
    assert doc is not None
