from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from veripr.control_plane import ControlPlaneStore
from veripr.control_plane_models import DeviceCapabilities, SyncedRunPayload
from veripr.memory import VeriPRMemoryStore
from veripr.models import ReviewMetrics, ReviewRun
from veripr.remote_worker import RemoteJobWorker


class _FakeAgent:
    def __init__(self, fail_times: int = 0) -> None:
        self.calls = 0
        self.fail_times = fail_times

    def review_repository(self, repo_path, **kwargs):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"transient boom #{self.calls}")
        if kwargs.get("on_event"):
            kwargs["on_event"]({"kind": "step", "label": "Analyzed PR diff"})
        return ReviewRun(
            run_id="run-remote-durable",
            owner_id=kwargs["owner_id"],
            repo_path=repo_path,
            target_label=f"github:{kwargs['pr_ref']}",
            created_at="2026-12-26T00:00:00+00:00",
            model="stub",
            metrics=ReviewMetrics(total_candidates=1, verified_count=1),
        )


def test_sqlite_restart_reopen_persistence_and_online_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "persistent.db"
    mem1 = VeriPRMemoryStore(db_path)
    cp1 = ControlPlaneStore(db_path)

    pair = cp1.create_pairing_session(owner_id="alice", device_name="Phone", platform="android", requested_scopes=["runs:read"])
    comp = cp1.complete_pairing(pairing_code=pair.pairing_code, capabilities=DeviceCapabilities(), allowed_repos=[])
    job = cp1.create_job(
        owner_id="alice",
        job_type="review_remote_pr",
        execution_target="remote_worker",
        target_device_id=None,
        payload={"pr_ref": "octocat/hello-world#7"},
    )
    mem1.save_run(
        ReviewRun(
            run_id="run-persist-1",
            owner_id="alice",
            repo_path="/repo",
            target_label="workspace",
            created_at="2026-12-26T00:00:00Z",
            model="stub",
            metrics=ReviewMetrics(total_candidates=0, verified_count=0),
        )
    )

    # Reopen brand-new store instances simulating full process restart
    mem2 = VeriPRMemoryStore(db_path)
    cp2 = ControlPlaneStore(db_path)
    assert mem2.get_run("run-persist-1", owner_id="alice") is not None
    assert len(cp2.list_devices("alice")) == 1
    assert cp2.list_devices("alice")[0].device_id == comp.device.device_id
    reloaded_job = cp2.get_job(job.job_id, "alice")
    assert reloaded_job is not None and reloaded_job.status == "queued"

    # WAL-safe online backup + SHA-256 sidecar + corruption recovery + restore + retention pruning
    from veripr.cli import main as cli_main
    from veripr.security import SQLiteSessionRevocationStore

    rev_store = SQLiteSessionRevocationStore(db_path)
    rev_store.revoke("revoked-sess-digest-1", 4102444800)

    backup_dir = tmp_path / "backups"
    backup_file = backup_dir / "veripr-backup-01.db"
    assert cli_main(["--db", str(db_path), "db", "backup", "--dest", str(backup_file), "--json"]) == 0
    assert backup_file.is_file()
    sha_file = backup_dir / "veripr-backup-01.db.sha256"
    assert sha_file.is_file()
    assert cli_main(["--db", str(db_path), "db", "restore", "--from", str(backup_file), "--verify-only", "--json"]) == 0

    # Corrupt live DB, then restore via CLI and verify runs, devices, jobs, and revoked_sessions survive
    db_path.write_bytes(b"corrupted-sqlite-bytes")
    assert cli_main(["--db", str(db_path), "db", "restore", "--from", str(backup_file), "--json"]) == 0
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
    assert VeriPRMemoryStore(db_path).get_run("run-persist-1", owner_id="alice") is not None
    assert ControlPlaneStore(db_path).get_job(job.job_id, "alice") is not None
    assert len(ControlPlaneStore(db_path).list_devices("alice")) == 1
    assert SQLiteSessionRevocationStore(db_path).is_revoked("revoked-sess-digest-1") is True

    # Retention pruning keeps only newest N .db backups (and removes stale .sha256 sidecars)
    import time as _time

    b2 = backup_dir / "veripr-backup-02.db"
    b3 = backup_dir / "veripr-backup-03.db"
    VeriPRMemoryStore(db_path).backup_to(b2, write_sha256=True, keep_last=2)
    _time.sleep(0.05)
    VeriPRMemoryStore(db_path).backup_to(b3, write_sha256=True, keep_last=2)
    remaining = sorted(p.name for p in backup_dir.glob("*.db"))
    assert len(remaining) == 2
    assert b3.name in remaining


def test_remote_worker_claim_race_lease_recovery_idempotency_and_exhaustion(tmp_path: Path) -> None:
    db_path = tmp_path / "worker.db"
    mem = VeriPRMemoryStore(db_path)
    cp = ControlPlaneStore(db_path)

    # 1. Duplicate claim race: exactly one worker wins
    j1 = cp.create_job(
        owner_id="alice",
        job_type="review_remote_pr",
        execution_target="remote_worker",
        target_device_id=None,
        payload={"pr_ref": "octocat/hello-world#10"},
    )
    with ThreadPoolExecutor(max_workers=6) as pool:
        claims = list(pool.map(lambda i: cp.claim_next_remote_job(f"w-{i}", lease_seconds=60), range(6)))
    winners = [c for c in claims if c is not None]
    assert len(winners) == 1
    claimed_job, lease_1 = winners[0]
    assert claimed_job.job_id == j1.job_id
    assert claimed_job.attempt_count == 1

    # 2. Expired lease recovered on startup -> stale lease completion rejected -> new worker completes idempotently
    future_now = datetime.now(timezone.utc) + timedelta(seconds=120)
    recovered = cp.recover_expired_remote_jobs(now=future_now, reason="Simulated worker crash")
    assert len(recovered) == 1 and recovered[0].status == "queued"

    fake_synced = SyncedRunPayload(
        run_id="run-remote-durable",
        owner_id="alice",
        device_id="remote-worker",
        repo_name="hello-world",
        target_label="github:octocat/hello-world#10",
        created_at="2026-12-26T00:00:00+00:00",
        model="stub",
    )
    stale_res, stale_new = cp.complete_remote_job(j1.job_id, "alice", "w-stale", lease_1, fake_synced)
    assert stale_res is None and stale_new is False

    # Re-claim & execute via managed RemoteJobWorker
    agent = _FakeAgent(fail_times=0)
    worker = RemoteJobWorker(cp, mem, worker_id="w-recovery", retry_backoff_seconds=0.0, agent_factory=lambda _m: agent)  # type: ignore[arg-type]
    assert worker.run_once() is True
    done = cp.get_job(j1.job_id, "alice")
    assert done is not None and done.status == "completed" and done.attempt_count == 2
    notifs_after = cp.list_notifications("alice")
    assert len(notifs_after) == 1

    # Idempotent replay of same completed result emits NO duplicate notification
    idem_job, idem_new = cp.complete_remote_job(j1.job_id, "alice", "w-other", "any", fake_synced)
    assert idem_job is not None and idem_job.status == "completed" and idem_new is False
    assert len(cp.list_notifications("alice")) == 1

    # 3. Retry exhaustion surfaces real exception & creates failure notification
    j_fail = cp.create_job(
        owner_id="alice",
        job_type="review_remote_pr",
        execution_target="remote_worker",
        target_device_id=None,
        payload={"pr_ref": "octocat/hello-world#99"},
    )
    always_fail = _FakeAgent(fail_times=10)
    fw = RemoteJobWorker(cp, mem, worker_id="w-fail", retry_backoff_seconds=0.0, agent_factory=lambda _m: always_fail)  # type: ignore[arg-type]
    for _ in range(3):
        assert fw.run_once() is True
    final_fail = cp.get_job(j_fail.job_id, "alice")
    assert final_fail is not None and final_fail.status == "failed"
    assert final_fail.attempt_count == 3
    assert "transient boom #3" in final_fail.error
    assert "transient boom #3" in fw.last_error
    assert any(n.job_id == j_fail.job_id and n.kind == "review_failed" for n in cp.list_notifications("alice"))
