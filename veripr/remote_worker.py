from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Callable

from .agent import VeriPRAgent
from .control_plane import ControlPlaneStore, build_minimal_synced_run
from .control_plane_models import JobRecord, SyncedRunPayload
from .github_bridge import parse_pr_reference
from .memory import VeriPRMemoryStore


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
    agent_factory: Callable[[str | None], VeriPRAgent] | None = None,
) -> SyncedRunPayload:
    """Run VeriPRAgent on a GitHub PR inside an isolated ephemeral directory and sync minimal results."""
    pr_ref = validate_remote_pr_ref(str(job.payload.get("pr_ref") or ""))
    model = job.payload.get("model") or None

    control_plane.append_job_event(
        job.job_id,
        job.owner_id,
        kind="start",
        message=f"Starting isolated remote PR review for {pr_ref}.",
        new_status="running",
    )

    with tempfile.TemporaryDirectory(prefix="veripr-remote-pr-") as tmp_dir:
        try:
            agent = agent_factory(model) if agent_factory else VeriPRAgent(model=model, memory=memory)
            run = agent.review_repository(
                tmp_dir,
                mode="auto",
                pr_ref=pr_ref,
                owner_id=job.owner_id,
                on_event=lambda ev: control_plane.append_job_event(
                    job.job_id,
                    job.owner_id,
                    kind=str(ev.get("kind") or "step"),
                    message=str(ev.get("label") or ev.get("message") or "Step completed"),
                ),
            )
            synced = build_minimal_synced_run(run, device_id="remote-worker")
            control_plane.save_synced_run(job.owner_id, "remote-worker", synced)
            control_plane.update_job_status(job.job_id, job.owner_id, "completed", result_run_id=synced.run_id)
            control_plane.append_job_event(
                job.job_id,
                job.owner_id,
                kind="completed",
                message=f"Completed remote review: {synced.verified_count} verified, {synced.quarantined_count} quarantined.",
            )
            control_plane.create_notification(
                owner_id=job.owner_id,
                kind="review_completed",
                title=f"Remote PR Review Complete: {pr_ref}",
                body=f"{synced.verified_count} verified, {synced.quarantined_count} quarantined ({synced.model}).",
                run_id=synced.run_id,
                job_id=job.job_id,
            )
            return synced
        except Exception as exc:
            control_plane.update_job_status(job.job_id, job.owner_id, "failed", error=str(exc))
            control_plane.append_job_event(
                job.job_id,
                job.owner_id,
                kind="error",
                message=f"Remote PR review failed: {exc}",
            )
            control_plane.create_notification(
                owner_id=job.owner_id,
                kind="review_failed",
                title=f"Remote PR Review Failed: {pr_ref}",
                body=str(exc)[:300],
                job_id=job.job_id,
            )
            raise
