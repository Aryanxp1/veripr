from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests._step_up_helpers import generate_p256_keypair_pem, make_device_key_proof
from veripr.control_plane import ControlPlaneStore
from veripr.control_plane_models import SyncedFindingSummary, SyncedRunPayload
from veripr.server import create_app


def _pair(client: TestClient, owner_tok: str, name: str, platform: str, scopes: list[str], *, pub_pem: str = "", require_bio: bool = False) -> tuple[str, str]:
    p = client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": f"Bearer {owner_tok}"},
        json={"device_name": name, "platform": platform, "requested_scopes": scopes},
    ).json()
    d = client.post(
        "/api/cloud/pairing/complete",
        json={
            "pairing_code": p["pairing_code"],
            "capabilities": {},
            "allowed_repos": [],
            "approval_public_key_pem": pub_pem,
            "approval_require_biometric": require_bio,
        },
    ).json()
    return d["device"]["device_id"], d["device_token"]


def _seed_synced(cp: ControlPlaneStore, owner_id: str, device_id: str, run_id: str = "run_lc_1") -> None:
    cp.save_synced_run(
        owner_id,
        device_id,
        SyncedRunPayload(
            run_id=run_id,
            owner_id=owner_id,
            device_id=device_id,
            repo_name="repo",
            target_label="ws",
            created_at=datetime.now(timezone.utc).isoformat(),
            model="stub",
            verified_count=1,
            findings=[
                SyncedFindingSummary(
                    id="f-1",
                    path="app.py",
                    title="Bug",
                    content="desc",
                    status="verified",
                    patch_diff="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-a=1\n+a=2\n",
                    patch_valid=True,
                    sandbox_mode="docker",
                    sandbox_ran=True,
                    sandbox_ok=True,
                    sandbox_status="verified",
                )
            ],
        ),
    )


def test_target_device_auth_enforced_identically_and_failed_dispatch_releases_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db = tmp_path / "lc.db"
    with TestClient(create_app(db_path=db)) as client:
        cp: ControlPlaneStore = client.app.state.control_plane  # type: ignore[attr-defined]
        priv_pem, pub_pem = generate_p256_keypair_pem()
        worker_id, worker_tok = _pair(client, "tok_alice", "Desktop", "windows", ["worker:execute", "jobs:read"])
        mobile_id, mobile_tok = _pair(
            client,
            "tok_alice",
            "Phone",
            "android",
            ["runs:read", "runs:decide", "runs:apply", "jobs:create", "jobs:read"],
            pub_pem=pub_pem,
            require_bio=True,
        )
        bob_worker_id, _ = _pair(client, "tok_bob", "BobPC", "windows", ["worker:execute"])
        _seed_synced(cp, "alice", worker_id)
        phone_hdr = {"Authorization": f"Bearer {mobile_tok}"}

        # Step-up biometric approval on mobile
        ch = client.post("/api/cloud/runs/run_lc_1/findings/f-1/approval-challenge", headers=phone_hdr).json()
        cred_id = ch["allowed_credentials"][0]["credential_id"]
        proof = make_device_key_proof(priv_pem, cred_id, ch["canonical_message"], confirmation_method="biometric")
        dec = client.post(
            "/api/cloud/runs/run_lc_1/findings/f-1/decision",
            headers=phone_hdr,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": proof},
        )
        assert dec.status_code == 200
        approval_token = dec.json()["approval_token"]

        # 1. Explicit target lacking worker:execute -> 403 (approval NOT consumed!)
        r_no_exec = client.post(
            "/api/cloud/jobs",
            headers=phone_hdr,
            json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": mobile_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
        )
        assert r_no_exec.status_code == 403
        assert "worker:execute" in r_no_exec.json()["detail"]

        # 2. Cross-owner target -> 404 (approval NOT consumed!)
        r_bob = client.post(
            "/api/cloud/jobs",
            headers=phone_hdr,
            json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": bob_worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
        )
        assert r_bob.status_code == 404

        # 3. Offline desktop -> 409 (approval NOT consumed!)
        r_off = client.post(
            "/api/cloud/jobs",
            headers=phone_hdr,
            json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
        )
        assert r_off.status_code == 409
        assert "offline" in r_off.json()["detail"].lower()

        # 4. Automatic selection with no online worker -> 409 (same rule!)
        r_auto_off = client.post(
            "/api/cloud/jobs",
            headers=phone_hdr,
            json={"job_type": "apply_patch", "execution_target": "local_desktop", "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
        )
        assert r_auto_off.status_code == 409

        # 5. Simulate WS dispatch failure -> reservation released cleanly, retry succeeds!
        hub = client.app.state.device_hub  # type: ignore[attr-defined]
        orig_dispatch = hub.dispatch_frame

        async def _fail_dispatch(*_a, **_kw):
            return False

        with client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {worker_tok}"}) as ws_dev:
            monkeypatch.setattr(hub, "dispatch_frame", _fail_dispatch)
            r_fail_send = client.post(
                "/api/cloud/jobs",
                headers=phone_hdr,
                json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
            )
            assert r_fail_send.status_code == 503
            monkeypatch.setattr(hub, "dispatch_frame", orig_dispatch)

            # Retry with the EXACT SAME approval_token + idempotency_key succeeds!
            r_ok = client.post(
                "/api/cloud/jobs",
                headers={**phone_hdr, "Idempotency-Key": "idem-apply-1"},
                json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
            )
            assert r_ok.status_code == 200, r_ok.text
            job_id = r_ok.json()["job_id"]
            # Drain any queued decision frame sent when the worker reconnected
            disp = ws_dev.receive_json()
            for _ in range(3):
                if disp.get("job_id") == job_id:
                    break
                disp = ws_dev.receive_json()
            assert disp["job_id"] == job_id

            # Exact idempotent retry returns the same job_id
            r_idem = client.post(
                "/api/cloud/jobs",
                headers={**phone_hdr, "Idempotency-Key": "idem-apply-1"},
                json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
            )
            assert r_idem.status_code == 200
            assert r_idem.json()["job_id"] == job_id

            # Idempotency key reused with DIFFERENT payload -> 409
            r_idem_bad = client.post(
                "/api/cloud/jobs",
                headers={**phone_hdr, "Idempotency-Key": "idem-apply-1"},
                json={"job_type": "review_local", "execution_target": "local_desktop", "target_device_id": worker_id, "repo_path": str(tmp_path)},
            )
            assert r_idem_bad.status_code == 409

            # Duplicate apply_patch without idempotency key -> 409 (unique active apply index!)
            r_dup = client.post(
                "/api/cloud/jobs",
                headers=phone_hdr,
                json={"job_type": "apply_patch", "execution_target": "local_desktop", "target_device_id": worker_id, "run_id": "run_lc_1", "finding_id": "f-1", "approval_token": approval_token},
            )
            assert r_dup.status_code == 409


def test_startup_recovery_reconciles_interrupted_reservations(tmp_path: Path) -> None:
    db = tmp_path / "recover.db"
    cp = ControlPlaneStore(db)
    now = datetime.now(timezone.utc)
    # Seed 2 patch authorizations in 'reserved' state
    with cp._session() as conn:
        for aid, jid, jstatus, res_exp in (
            ("auth-orphan", "job-orphan", "queued", (now - timedelta(seconds=10)).isoformat()),
            ("auth-sent", "job-sent", "dispatched", (now - timedelta(seconds=10)).isoformat()),
        ):
            conn.execute(
                """
                INSERT INTO cp_jobs (job_id, owner_id, job_type, execution_target, target_device_id, status, payload_json, events_json, created_at, updated_at)
                VALUES (?, 'alice', 'apply_patch', 'local_desktop', 'dev-1', ?, '{}', '[]', ?, ?)
                """,
                (jid, jstatus, now.isoformat(), now.isoformat()),
            )
            conn.execute(
                """
                INSERT INTO cp_patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, actor, state, reserved_by_job_id, reserved_at, reservation_expires_at, expires_at, created_at)
                VALUES (?, ?, 'alice', 'r1', 'f1', 'ph', 'alice', 'reserved', ?, ?, ?, ?, ?)
                """,
                (aid, f"th-{aid}", jid, now.isoformat(), res_exp, (now + timedelta(minutes=5)).isoformat(), now.isoformat()),
            )

    summary = cp.recover_interrupted_approval_reservations(now=now)
    assert summary["released"] == 1
    assert summary["committed"] == 1
    assert summary["cancelled_jobs"] == 1
    assert cp.get_job("job-orphan", "alice").status == "failed"  # type: ignore[union-attr]
    with cp._session() as conn:
        states = {str(r["auth_id"]): str(r["state"]) for r in conn.execute("SELECT auth_id, state FROM cp_patch_authorizations").fetchall()}
    assert states["auth-orphan"] == "available"
    assert states["auth-sent"] == "consumed"


def test_stale_lease_rejected_apply_never_auto_requeues_and_cancel_releases_reservation(tmp_path: Path) -> None:
    db = tmp_path / "hardened_cp.db"
    cp = ControlPlaneStore(db)
    j = cp.create_job(
        owner_id="alice",
        job_type="review_remote_pr",
        execution_target="remote_worker",
        target_device_id=None,
        payload={"pr_ref": "org/repo#1"},
    )
    claimed = cp.claim_specific_remote_job(j.job_id, "alice", "rw-1", lease_seconds=10)
    assert claimed is not None
    _, lease_tok = claimed
    # Cannot double-claim running job
    assert cp.claim_specific_remote_job(j.job_id, "alice", "rw-2", lease_seconds=10) is None

    # Expire lease artificially -> stale worker cannot renew, complete, or fail
    with cp._session() as conn:
        conn.execute(
            "UPDATE cp_jobs SET lease_expires_at = ? WHERE job_id = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(), j.job_id),
        )
    assert cp.renew_remote_job_lease(j.job_id, "rw-1", lease_tok) is False
    dummy_run = SyncedRunPayload(
        run_id="r-stale", owner_id="alice", device_id="remote-worker", repo_name="repo", target_label="pr",
        created_at=datetime.now(timezone.utc).isoformat(), model="stub",
    )
    done_job, newly = cp.complete_remote_job(j.job_id, "alice", "rw-1", lease_tok, dummy_run)
    assert done_job is None and newly is False
    assert cp.fail_remote_job(j.job_id, "alice", "rw-1", lease_tok, "late err") is None

    # apply_patch without synced_run proof is rejected, and interrupted apply_patch FAILS instead of auto-requeueing
    ja, _ = cp.create_job_with_reservation(
        job_id="job-apply-1",
        owner_id="alice",
        job_type="apply_patch",
        execution_target="local_desktop",
        target_device_id="dev-1",
        payload={"run_id": "r1", "finding_id": "f1"},
        apply_run_id="r1",
        apply_finding_id="f1",
    )
    assert ja is not None and ja.max_attempts == 1
    dja, dtok = cp.mark_job_dispatched(ja.job_id, "alice", "dev-1")
    assert dja is not None
    _, _, no_proof_err = cp.validate_and_complete_device_job(
        ja.job_id, "alice", "dev-1", ok=True, job_type="apply_patch", attempt=1, dispatch_token=dtok, synced_run=None
    )
    assert "requires synced_run" in no_proof_err.lower()
    requeued = cp.requeue_interrupted_jobs_for_device("alice", "dev-1", reason="disconnect")
    assert len(requeued) == 1 and requeued[0].status == "failed"

    # Cancelling a queued apply_patch releases its reserved patch authorization
    now = datetime.now(timezone.utc)
    with cp._session() as conn:
        conn.execute(
            """
            INSERT INTO cp_patch_authorizations
                (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, actor, state, reserved_by_job_id, reserved_at, reservation_expires_at, expires_at, created_at)
            VALUES ('auth-c', 'th-c', 'alice', 'r2', 'f2', 'ph', 'alice', 'reserved', 'job-c', ?, ?, ?, ?)
            """,
            (now.isoformat(), (now + timedelta(seconds=60)).isoformat(), (now + timedelta(minutes=5)).isoformat(), now.isoformat()),
        )
    jc, _ = cp.create_job_with_reservation(
        job_id="job-c",
        owner_id="alice",
        job_type="apply_patch",
        execution_target="local_desktop",
        target_device_id="dev-1",
        payload={"run_id": "r2", "finding_id": "f2"},
        apply_run_id="r2",
        apply_finding_id="f2",
        approval_auth_id="auth-c",
    )
    assert jc is not None
    cancelled = cp.cancel_job("job-c", "alice")
    assert cancelled is not None and cancelled.status == "cancelled"
    with cp._session() as conn:
        row = conn.execute("SELECT state, reserved_by_job_id FROM cp_patch_authorizations WHERE auth_id = 'auth-c'").fetchone()
    assert str(row["state"]) == "available" and str(row["reserved_by_job_id"]) == ""
