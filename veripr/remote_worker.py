from __future__ import annotations

import logging
import os
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Callable

from .agent import VeriPRAgent
from .control_plane import ControlPlaneStore, build_minimal_synced_run
from .control_plane_models import JobRecord, SyncedRunPayload
from .github_bridge import parse_pr_reference
from .memory import VeriPRMemoryStore

logger = logging.getLogger(__name__)


def validate_remote_pr_ref(pr_ref: str) -> str:
    """Reject local paths strictly — remote workers only execute against public/tokenized GitHub PR refs."""
    cleaned = (pr_ref or "").strip()
    if not cleaned:
        raise ValueError("Remote PR worker requires a GitHub PR reference (owner/repo#123 or URL).")
    if os.path.isabs(cleaned) or cleaned.startswith((".", "~")) or Path(cleaned).exists():
        raise ValueError("Local filesystem paths are forbidden on remote PR workers.")
    owner_repo, number = parse_pr_reference(cleaned)
    return f"{owner_repo}#{number}"


def execute_remote_pr_job(
    job: JobRecord,
    control_plane: ControlPlaneStore,
    memory: VeriPRMemoryStore,
    *,
    worker_id: str | None = None,
    lease_token: str | None = None,
    lease_seconds: int = 120,
    retry_backoff_seconds: float = 1.0,
    agent_factory: Callable[[str | None], VeriPRAgent] | None = None,
) -> SyncedRunPayload:
    """Run VeriPRAgent on a GitHub PR inside an isolated ephemeral directory with lease-bound persistence."""
    pr_ref = validate_remote_pr_ref(str(job.payload.get("pr_ref") or ""))
    model = job.payload.get("model") or None
    eff_worker = worker_id or f"rw-direct-{uuid.uuid4().hex[:8]}"

    eff_lease = lease_token or ""
    if not eff_lease:
        claimed = control_plane.claim_next_remote_job(eff_worker, lease_seconds=lease_seconds)
        if claimed is not None and claimed[0].job_id == job.job_id:
            job, eff_lease = claimed
        else:
            control_plane.append_job_event(
                job.job_id,
                job.owner_id,
                kind="start",
                message=f"Starting isolated remote PR review for {pr_ref}.",
                new_status="running",
            )
            with control_plane._session() as conn:
                row = conn.execute(
                    "SELECT worker_id, lease_token FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                    (job.job_id, job.owner_id),
                ).fetchone()
            if row and row["lease_token"]:
                eff_worker = str(row["worker_id"] or eff_worker)
                eff_lease = str(row["lease_token"])
            else:
                eff_lease = uuid.uuid4().hex
                with control_plane._session() as conn:
                    conn.execute(
                        "UPDATE cp_jobs SET worker_id = ?, lease_token = ?, attempt_count = MAX(attempt_count, 1) WHERE job_id = ? AND owner_id = ?",
                        (eff_worker, eff_lease, job.job_id, job.owner_id),
                    )
    else:
        control_plane.append_job_event(
            job.job_id,
            job.owner_id,
            kind="start",
            message=f"Starting isolated remote PR review for {pr_ref} (attempt {job.attempt_count}/{job.max_attempts}).",
        )

    def _on_progress(ev: dict) -> None:
        control_plane.renew_remote_job_lease(job.job_id, eff_worker, eff_lease, lease_seconds=lease_seconds)
        control_plane.append_job_event(
            job.job_id,
            job.owner_id,
            kind=str(ev.get("kind") or "step"),
            message=str(ev.get("label") or ev.get("message") or "Step completed"),
        )

    with tempfile.TemporaryDirectory(prefix="veripr-remote-pr-") as tmp_dir:
        try:
            agent = agent_factory(model) if agent_factory else VeriPRAgent(model=model, memory=memory)
            run = agent.review_repository(
                tmp_dir,
                mode="auto",
                pr_ref=pr_ref,
                owner_id=job.owner_id,
                on_event=_on_progress,
            )
            synced = build_minimal_synced_run(run, device_id="remote-worker")
            done_job, _ = control_plane.complete_remote_job(
                job.job_id,
                job.owner_id,
                eff_worker,
                eff_lease,
                synced,
            )
            if done_job is None:
                raise RuntimeError(f"Remote job {job.job_id} lost its lease before completion could be committed.")
            return synced
        except ValueError as exc:
            control_plane.fail_remote_job(
                job.job_id,
                job.owner_id,
                eff_worker,
                eff_lease,
                str(exc),
                retryable=False,
            )
            raise
        except Exception as exc:
            logger.exception("Remote PR job %s failed on worker %s", job.job_id, eff_worker)
            control_plane.fail_remote_job(
                job.job_id,
                job.owner_id,
                eff_worker,
                eff_lease,
                f"{type(exc).__name__}: {exc}",
                retryable=True,
                retry_backoff_seconds=retry_backoff_seconds,
            )
            raise


class RemoteJobWorker:
    """Managed durable background worker claiming leased remote PR jobs from SQLite."""

    def __init__(
        self,
        control_plane: ControlPlaneStore,
        memory: VeriPRMemoryStore,
        *,
        worker_id: str | None = None,
        lease_seconds: int = 120,
        poll_interval_seconds: float = 0.5,
        retry_backoff_seconds: float = 1.0,
        agent_factory: Callable[[str | None], VeriPRAgent] | None = None,
    ) -> None:
        self.control_plane = control_plane
        self.memory = memory
        self.worker_id = worker_id or f"rw-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.lease_seconds = lease_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.retry_backoff_seconds = retry_backoff_seconds
        self.agent_factory = agent_factory
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_error = ""

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self.control_plane.recover_expired_remote_jobs(
                reason="Worker startup recovered job with expired lease."
            )
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"veripr-remote-worker-{self.worker_id}",
                daemon=True,
            )
            self._thread.start()

    def wake(self) -> None:
        self._wake_event.set()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def run_once(self) -> bool:
        """Recover expired leases, claim at most one eligible job, and execute it durably."""
        self.control_plane.recover_expired_remote_jobs()
        claimed = self.control_plane.claim_next_remote_job(
            self.worker_id, lease_seconds=self.lease_seconds
        )
        if claimed is None:
            return False
        job, lease_token = claimed
        try:
            execute_remote_pr_job(
                job,
                self.control_plane,
                self.memory,
                worker_id=self.worker_id,
                lease_token=lease_token,
                lease_seconds=self.lease_seconds,
                retry_backoff_seconds=self.retry_backoff_seconds,
                agent_factory=self.agent_factory,
            )
            self.last_error = ""
        except Exception as exc:
            self.last_error = f"{job.job_id}: {type(exc).__name__}: {exc}"
            logger.warning("RemoteJobWorker %s recorded failure for %s: %s", self.worker_id, job.job_id, exc)
        return True

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                did_work = self.run_once()
            except Exception as exc:
                self.last_error = f"worker_loop: {type(exc).__name__}: {exc}"
                logger.exception("RemoteJobWorker %s loop error", self.worker_id)
                did_work = False
            if not did_work:
                self._wake_event.wait(timeout=self.poll_interval_seconds)
                self._wake_event.clear()
