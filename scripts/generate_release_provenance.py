#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

_DEFAULT_SOURCE_DATE_EPOCH = 1735689600
_BUILD_INPUT_FILES = (
    "pyproject.toml",
    "frontend/package-lock.json",
    "mobile/package-lock.json",
    "vscode-extension/package-lock.json",
    "desktop/src-tauri/Cargo.toml",
    ".github/workflows/release-desktop-mobile.yml",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_git_epoch(repo_root: Path) -> int:
    env_val = (os.getenv("SOURCE_DATE_EPOCH") or "").strip()
    if env_val.isdigit():
        return int(env_val)
    try:
        out = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            cwd=str(repo_root),
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out.isdigit():
            return int(out)
    except Exception:
        pass
    return _DEFAULT_SOURCE_DATE_EPOCH


def _detect_git_sha(repo_root: Path) -> str:
    env_sha = (os.getenv("GITHUB_SHA") or "").strip()
    if env_sha:
        return env_sha
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def _detect_git_dirty(repo_root: Path) -> bool | None:
    try:
        out = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=str(repo_root),
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
        return bool(out.strip())
    except Exception:
        return None


def _collect_build_input_digests(repo_root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for rel in _BUILD_INPUT_FILES:
        p = repo_root / rel
        if p.is_file():
            digests[rel] = _sha256_file(p)
    return digests


def _signing_status_for_artifact(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".apk") and "debug" in low:
        return "debug-signed"
    if low.endswith(".apk"):
        return "unsigned_or_external_keystore"
    if low.endswith(".exe") or low.endswith(".dmg") or low.endswith(".deb") or low.endswith(".appimage"):
        return "unsigned"
    if low.endswith(".vsix"):
        return "unsigned"
    if low.endswith(".zip"):
        return "unsigned_archive"
    return "unknown"


def normalize_zip_timestamps(zip_path: Path, epoch: int = _DEFAULT_SOURCE_DATE_EPOCH) -> None:
    """Rewrite a .zip/.vsix archive with sorted entry order and deterministic timestamps."""
    dt = datetime.fromtimestamp(max(315532800, int(epoch)), tz=timezone.utc)
    zip_dt = (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    tmp_path = zip_path.with_suffix(zip_path.suffix + ".repro.tmp")
    with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(
        tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zout:
        for info in sorted(zin.infolist(), key=lambda i: i.filename):
            data = zin.read(info.filename)
            new_info = zipfile.ZipInfo(filename=info.filename, date_time=zip_dt)
            new_info.external_attr = info.external_attr
            new_info.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(new_info, data)
    shutil.move(str(tmp_path), str(zip_path))


def verify_provenance_against_checksums(provenance_path: Path, checksums_path: Path) -> tuple[bool, str]:
    """Verify exact 1-to-1 subject/digest parity between provenance JSON and SHA256SUMS.txt."""
    if not provenance_path.is_file():
        return False, f"Provenance file not found: {provenance_path}"
    if not checksums_path.is_file():
        return False, f"Checksums file not found: {checksums_path}"
    doc = json.loads(provenance_path.read_text(encoding="utf-8"))
    subjects: dict[str, str] = {}
    for entry in doc.get("subject") or []:
        name = str(entry.get("name") or "").strip()
        sha = str((entry.get("digest") or {}).get("sha256") or "").strip().lower()
        if not name or not sha:
            return False, f"Malformed subject entry in provenance: {entry!r}"
        subjects[name] = sha

    checksums: dict[str, str] = {}
    prov_name = provenance_path.name
    for line in checksums_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            return False, f"Malformed checksum line: {line!r}"
        sha, fname = parts[0].strip().lower(), parts[1].strip().lstrip("*")
        if fname in {checksums_path.name, prov_name}:
            continue
        checksums[fname] = sha

    if set(subjects.keys()) != set(checksums.keys()):
        only_prov = sorted(set(subjects) - set(checksums))
        only_chk = sorted(set(checksums) - set(subjects))
        return False, f"Subject mismatch between provenance and SHA256SUMS.txt (only_prov={only_prov}, only_checksums={only_chk})."
    for name, sha in sorted(subjects.items()):
        if checksums[name] != sha:
            return False, f"SHA-256 mismatch for {name}: provenance={sha} != checksums={checksums[name]}."
    return True, f"Verified {len(subjects)} subject digest(s) match SHA256SUMS.txt."


def generate_provenance(
    artifacts_dir: Path,
    *,
    output_path: Path,
    repo_root: Path | None = None,
    repository: str = "",
    ref: str = "",
    workflow_run_id: str = "",
    normalize_zips: bool = False,
    allow_unknown_sha: bool = False,
    require_clean: bool = False,
) -> dict[str, object]:
    root = repo_root or Path(__file__).resolve().parent.parent
    epoch = _detect_git_epoch(root)
    commit_sha = _detect_git_sha(root)
    if commit_sha == "unknown" and not allow_unknown_sha:
        raise ValueError("Refusing to emit provenance with unknown git commit SHA (pass --allow-unknown-sha to override).")
    git_dirty = _detect_git_dirty(root)
    if require_clean and git_dirty is not False:
        raise ValueError(f"Refusing to emit release provenance from dirty or unverified working tree (git_dirty={git_dirty!r}).")

    build_inputs = _collect_build_input_digests(root)
    subjects: list[dict[str, object]] = []
    artifact_metadata: list[dict[str, object]] = []

    files = sorted(
        p
        for p in artifacts_dir.iterdir()
        if p.is_file() and p.name not in {output_path.name, "SHA256SUMS.txt"}
    )
    if normalize_zips:
        for p in files:
            if p.suffix.lower() in {".zip", ".vsix"}:
                normalize_zip_timestamps(p, epoch=epoch)

    for p in files:
        digest = _sha256_file(p)
        size = p.stat().st_size
        subjects.append({
            "name": p.name,
            "digest": {"sha256": digest},
        })
        artifact_metadata.append({
            "name": p.name,
            "bytes": size,
            "sha256": digest,
            "signing_status": _signing_status_for_artifact(p.name),
            "verified_signature": False,
        })

    doc: dict[str, object] = {
        "_type": "https://in-toto.io/Statement/v1",
        "predicateType": "https://slsa.dev/provenance/v1",
        "subject": subjects,
        "predicate": {
            "buildDefinition": {
                "buildType": "https://github.com/Aryanxp1/veripr/release-desktop-mobile/v1",
                "externalParameters": {
                    "repository": repository or os.getenv("GITHUB_REPOSITORY") or "Aryanxp1/veripr",
                    "ref": ref or os.getenv("GITHUB_REF") or "",
                    "commit_sha": commit_sha,
                    "git_dirty": git_dirty,
                    "source_date_epoch": epoch,
                    "pythonhashseed": os.getenv("PYTHONHASHSEED") or "0",
                    "build_inputs_sha256": build_inputs,
                },
                "resolvedDependencies": [
                    {
                        "uri": f"git+https://github.com/{repository or os.getenv('GITHUB_REPOSITORY') or 'Aryanxp1/veripr'}",
                        "digest": {"gitCommit": commit_sha},
                    }
                ],
            },
            "runDetails": {
                "builder": {
                    "id": os.getenv("GITHUB_WORKFLOW_REF") or "local-dev",
                    "version": {
                        "os": platform.platform(),
                        "python": sys.version.split()[0],
                    },
                },
                "metadata": {
                    "invocationId": workflow_run_id or os.getenv("GITHUB_RUN_ID") or "local",
                    "finishedOn": datetime.now(timezone.utc).isoformat(),
                },
            },
            "veriprArtifacts": artifact_metadata,
            "signingDisclosure": (
                "No Authenticode (Windows), Apple Developer ID / notarization (macOS), GPG package signing "
                "(Linux), or Play Store release keystore (Android) signing infrastructure is configured. "
                "Desktop installers (.exe/.dmg/.deb/.AppImage) are unsigned (OS warnings expected); "
                "Android APK is debug-signed for sideloading only. Do not treat checksums as publisher code signatures."
            ),
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate or verify SLSA v1.0 build provenance JSON for VeriPR release assets.")
    ap.add_argument("artifacts_dir", help="Directory containing built release artifacts.")
    ap.add_argument("--out", default="", help="Output path (defaults to <artifacts_dir>/veripr-build-provenance.json).")
    ap.add_argument("--normalize-zips", action="store_true", help="Normalize .zip/.vsix timestamps to SOURCE_DATE_EPOCH.")
    ap.add_argument("--allow-unknown-sha", action="store_true", help="Allow emitting provenance if git HEAD SHA is unavailable.")
    ap.add_argument("--require-clean", action="store_true", help="Fail if the working tree is dirty or git status is unavailable.")
    ap.add_argument("--verify-checksums", default="", help="Verify provenance JSON subjects match the given SHA256SUMS.txt.")
    args = ap.parse_args()
    art_dir = Path(args.artifacts_dir)
    if not art_dir.is_dir():
        print(f"Artifacts directory not found: {art_dir}", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else (art_dir / "veripr-build-provenance.json")
    if args.verify_checksums:
        ok, msg = verify_provenance_against_checksums(out, Path(args.verify_checksums))
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    try:
        doc = generate_provenance(
            art_dir,
            output_path=out,
            normalize_zips=args.normalize_zips,
            allow_unknown_sha=args.allow_unknown_sha,
            require_clean=args.require_clean,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {out} ({len(doc['subject'])} subject(s)).")  # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
