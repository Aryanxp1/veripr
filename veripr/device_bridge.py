from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse, urlunparse

from .agent import VeriPRAgent
from .control_plane import build_minimal_synced_run
from .control_plane_models import (
    WsHeartbeatFrame,
    WsHelloFrame,
    WsJobErrorFrame,
    WsJobProgressFrame,
    WsJobResultFrame,
)
from .desktop_setup import build_device_capabilities, is_repo_path_allowed, load_desktop_config
from .github_bridge import apply_approved_patch, resolve_target_input
from .memory import VeriPRMemoryStore
from .models import compute_patch_hash
from .sandbox import verify_patch_in_sandbox
from .secret_store import EncryptedSecretStore

_ALLOWED_JOB_TYPES = {"review_local", "verify_sandbox", "decision", "apply_patch"}
_FORBIDDEN_PAYLOAD_KEYS = {"command", "shell", "cmd", "script", "exec", "powershell", "bash"}


def to_device_ws_url(cloud_url: str) -> str:
    parsed = urlparse(cloud_url.strip().rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = f"{parsed.path.rstrip('/')}/api/cloud/ws/device"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


def _load_owned_run(memory: VeriPRMemoryStore, run_id: str, owner_id: str):
    run = memory.get_run(run_id, owner_id=owner_id)
    if run is None and owner_id == "local":
        run = memory.get_run(run_id, owner_id="local")
    return run


def handle_dispatched_frame(
    frame: dict[str, Any],
    *,
    device_id: str,
    owner_id: str,
    memory: VeriPRMemoryStore,
    config_path: str | None = None,
    emit_progress: Callable[[dict[str, Any]], None] | None = None,
    agent_factory: Callable[[str | None], VeriPRAgent] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """
    Execute a single strict-allowlisted job dispatched from the Cloud Control Plane.
    Enforces allowed_repos, rejects unknown types / shell keys, binds frames to (job_id, job_type, attempt, dispatch_token),
    and NEVER overrides fail-closed patch verification.
    """
    job_id = str(frame.get("job_id") or "")
    job_type = str(frame.get("job_type") or "")
    attempt = int(frame["attempt"]) if frame.get("attempt") is not None else None
    dispatch_token = str(frame.get("dispatch_token") or "")
    payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}

    def _err_frame(code: str, error: str) -> dict[str, Any]:
        return WsJobErrorFrame(
            job_id=job_id,
            job_type=job_type if job_type in _ALLOWED_JOB_TYPES else None,  # type: ignore[arg-type]
            attempt=attempt,
            dispatch_token=dispatch_token,
            code=code,
            error=error,
        ).model_dump()

    if any(k in payload for k in _FORBIDDEN_PAYLOAD_KEYS):
        return _err_frame("forbidden_payload", "Arbitrary shell or command execution payloads are strictly forbidden.")

    if job_type not in _ALLOWED_JOB_TYPES:
        return _err_frame("unsupported_job_type", f"Job type {job_type!r} is not allowed on local desktop bridge.")

    cfg = load_desktop_config(config_path)
    allowed_repos = list(cfg.get("allowed_repos") or [])

    try:
        if job_type == "review_local":
            repo_path_raw = str(payload.get("repo_path") or "").strip()
            pr_ref_raw = payload.get("pr_ref") or None
            resolved_dir, resolved_pr, is_remote = resolve_target_input(repo_path_raw, pr_ref=pr_ref_raw)
            if not is_remote and not is_repo_path_allowed(str(resolved_dir), allowed_repos):
                return _err_frame("repo_not_allowed", f"Repository path {resolved_dir} is not in desktop allowed_repos.")
            model = payload.get("model") or None
            mode = str(payload.get("mode") or "auto")
            eff_mode = "auto" if (is_remote and mode in ("workspace", "staged")) else mode
            agent = agent_factory(model) if agent_factory else VeriPRAgent(model=model, memory=memory)

            def _on_ev(ev: dict[str, Any]) -> None:
                if emit_progress:
                    emit_progress(
                        WsJobProgressFrame(
                            job_id=job_id,
                            job_type="review_local",
                            attempt=attempt,
                            dispatch_token=dispatch_token,
                            event_id=f"ev-{uuid.uuid4().hex[:12]}",
                            kind=str(ev.get("kind") or "step"),
                            message=str(ev.get("label") or ev.get("message") or "Step completed"),
                            data=ev if isinstance(ev, dict) else {},
                        ).model_dump()
                    )

            run = agent.review_repository(
                str(resolved_dir),
                mode=eff_mode,  # type: ignore[arg-type]
                pr_ref=resolved_pr,
                owner_id=owner_id,
                on_event=_on_ev,
                should_stop=should_stop,
            )
            synced = build_minimal_synced_run(run, device_id=device_id)
            return WsJobResultFrame(
                job_id=job_id,
                job_type="review_local",
                attempt=attempt,
                dispatch_token=dispatch_token,
                ok=True,
                message=f"Review completed: {synced.verified_count} verified, {synced.quarantined_count} quarantined.",
                synced_run=synced,
            ).model_dump()

        if job_type == "verify_sandbox":
            run_id = str(payload.get("run_id") or "")
            finding_id = str(payload.get("finding_id") or "")
            run = _load_owned_run(memory, run_id, owner_id)
            if run is None:
                return _err_frame("not_found", f"Run {run_id} not found.")
            finding = next((f for f in run.findings if f.id == finding_id), None)
            if finding is None:
                return _err_frame("not_found", f"Finding {finding_id} not found.")
            res = verify_patch_in_sandbox(run.repo_path, finding)
            finding.sandbox_verification = res
            memory.save_run(run)
            synced = build_minimal_synced_run(run, device_id=device_id)
            return WsJobResultFrame(
                job_id=job_id,
                job_type="verify_sandbox",
                attempt=attempt,
                dispatch_token=dispatch_token,
                ok=res.ok,
                message=res.summary,
                synced_run=synced,
                data={"sandbox_result": res.model_dump()},
            ).model_dump()

        if job_type == "decision":
            run_id = str(payload.get("run_id") or "")
            finding_id = str(payload.get("finding_id") or "")
            decision = str(payload.get("decision") or "")
            reason = str(payload.get("reason") or "")
            approved_patch_hash = str(payload.get("approved_patch_hash") or "").strip()
            approval_auth_id = str(payload.get("approval_auth_id") or "").strip()
            if decision not in {"approved", "rejected"}:
                return _err_frame("invalid_decision", f"Invalid decision: {decision!r}")
            run = _load_owned_run(memory, run_id, owner_id)
            if run is None:
                return _err_frame("not_found", f"Run {run_id} not found.")
            finding = next((f for f in run.findings if f.id == finding_id), None)
            if finding is None:
                return _err_frame("not_found", f"Finding {finding_id} not found.")
            if decision == "approved":
                if not approved_patch_hash or not approval_auth_id:
                    return _err_frame(
                        "missing_approval_binding",
                        "Cloud approval dispatch requires approved_patch_hash and approval_auth_id.",
                    )
                local_hash = compute_patch_hash(finding)
                if local_hash != approved_patch_hash:
                    return _err_frame(
                        "patch_hash_mismatch",
                        "Local finding patch_diff does not match the patch approved in the Cloud UI.",
                    )
                finding.approved_patch_hash = local_hash
                finding.approval_credential_id = str(payload.get("approval_credential_id") or "")
                finding.approval_proof_type = str(payload.get("approval_proof_type") or "")
                memory.issue_trusted_patch_authorization(
                    owner_id=run.owner_id or owner_id,
                    run_id=run.run_id,
                    finding_id=finding.id,
                    patch_hash=local_hash,
                    ui_source="cloud_ui",
                    actor=owner_id,
                    auth_id=approval_auth_id,
                )
            else:
                finding.approved_patch_hash = ""
            finding.human_decision = decision  # type: ignore[assignment]
            finding.human_decision_source = "cloud_ui"
            finding.human_decision_actor = owner_id
            finding.human_decision_at = datetime.now(timezone.utc).isoformat()
            finding.human_decision_reason = reason
            memory.record_feedback(
                repo_path=run.repo_path,
                path=finding.path,
                title=finding.title,
                existing_code=finding.existing_code,
                decision=decision,
                rule_matched=finding.rule_matched,
                reason=reason,
                owner_id=run.owner_id or owner_id,
            )
            memory.save_run(run)
            synced = build_minimal_synced_run(run, device_id=device_id)
            return WsJobResultFrame(
                job_id=job_id,
                job_type="decision",
                attempt=attempt,
                dispatch_token=dispatch_token,
                ok=True,
                message=f"Recorded decision '{decision}' for {finding_id}.",
                synced_run=synced,
            ).model_dump()

        # job_type == "apply_patch": ALWAYS fail-closed, NEVER allow remote unverified override.
        run_id = str(payload.get("run_id") or "")
        finding_id = str(payload.get("finding_id") or "")
        approval_auth_id = str(payload.get("approval_auth_id") or "").strip()
        approved_patch_hash = str(payload.get("approved_patch_hash") or "").strip()
        if payload.get("allow_unverified_override"):
            return _err_frame("override_forbidden", "Unverified patch overrides are strictly forbidden over the remote device bridge.")
        run = _load_owned_run(memory, run_id, owner_id)
        if run is None:
            return _err_frame("not_found", f"Run {run_id} not found.")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            return _err_frame("not_found", f"Finding {finding_id} not found.")
        if approved_patch_hash and compute_patch_hash(finding) != approved_patch_hash:
            return _err_frame("patch_hash_mismatch", "Local patch diff differs from the approved patch hash.")
        ok, msg = apply_approved_patch(
            run.repo_path,
            finding,
            allow_unverified_override=False,
            require_trusted_approval_source=True,
            approval_auth_id=approval_auth_id,
            memory=memory,
            owner_id=run.owner_id or owner_id,
            run_id=run.run_id,
            require_authorization=True,
        )
        if not ok:
            return _err_frame("patch_refused", msg)
        finding.human_decision = "applied"
        memory.save_run(run)
        synced = build_minimal_synced_run(run, device_id=device_id)
        return WsJobResultFrame(
            job_id=job_id,
            job_type="apply_patch",
            attempt=attempt,
            dispatch_token=dispatch_token,
            ok=True,
            message=msg,
            synced_run=synced,
        ).model_dump()
    except Exception as exc:
        return _err_frame("execution_error", str(exc))


class LocalDeviceBridge:
    """Outbound-only WebSocket client linking the local desktop backend to the Cloud Control Plane."""

    def __init__(self, memory: VeriPRMemoryStore, secret_store: EncryptedSecretStore) -> None:
        self.memory = memory
        self.secret_store = secret_store
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._connected = False
        self._last_error = ""
        self._lock = threading.Lock()
        self._seen_dispatches: set[tuple[str, int]] = set()
        self._cancel_flags: dict[str, threading.Event] = {}

    def status(self) -> dict[str, Any]:
        cloud_url = self.secret_store.get_secret("CLOUD_URL") or ""
        device_id = self.secret_store.get_secret("CLOUD_DEVICE_ID") or ""
        paired = bool(cloud_url and device_id and self.secret_store.get_secret("CLOUD_DEVICE_TOKEN"))
        with self._lock:
            return {
                "paired": paired,
                "connected": self._connected,
                "cloud_url": cloud_url,
                "device_id": device_id,
                "last_error": self._last_error,
            }

    def start_if_paired(self) -> bool:
        if not self.status()["paired"]:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="veripr-device-bridge", daemon=True)
        self._thread.start()
        return True

    def stop(self, *, clear_pairing: bool = False) -> None:
        self._stop_event.set()
        if clear_pairing:
            for k in ("CLOUD_URL", "CLOUD_DEVICE_ID", "CLOUD_OWNER_ID", "CLOUD_DEVICE_TOKEN"):
                self.secret_store.delete_secret(k)
        with self._lock:
            self._connected = False
            if clear_pairing:
                self._last_error = ""

    def _run_loop(self) -> None:
        asyncio.run(self._async_loop())

    async def _async_loop(self) -> None:
        import websockets

        backoff = 1.0
        while not self._stop_event.is_set():
            cloud_url = self.secret_store.get_secret("CLOUD_URL") or ""
            device_id = self.secret_store.get_secret("CLOUD_DEVICE_ID") or ""
            owner_id = self.secret_store.get_secret("CLOUD_OWNER_ID") or "local"
            token = self.secret_store.get_secret("CLOUD_DEVICE_TOKEN") or ""
            if not (cloud_url and device_id and token):
                break
            ws_url = to_device_ws_url(cloud_url)
            try:
                async with websockets.connect(
                    ws_url,
                    additional_headers={"Authorization": f"Bearer {token}"},
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    with self._lock:
                        self._connected = True
                        self._last_error = ""
                    backoff = 1.0
                    cfg = load_desktop_config()
                    hello = WsHelloFrame(
                        device_id=device_id,
                        capabilities=build_device_capabilities(self.secret_store),
                        allowed_repos=list(cfg.get("allowed_repos") or []),
                    )
                    await ws.send(hello.model_dump_json())

                    async def _heartbeat() -> None:
                        while not self._stop_event.is_set():
                            await asyncio.sleep(25)
                            c = load_desktop_config()
                            hb = WsHeartbeatFrame(
                                device_id=device_id,
                                capabilities=build_device_capabilities(self.secret_store),
                                allowed_repos=list(c.get("allowed_repos") or []),
                            )
                            await ws.send(hb.model_dump_json())

                    hb_task = asyncio.create_task(_heartbeat())
                    try:
                        while not self._stop_event.is_set():
                            try:
                                raw_msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                            except asyncio.TimeoutError:
                                continue
                            frame = json.loads(raw_msg) if isinstance(raw_msg, str) else {}
                            if frame.get("type") == "job_cancel":
                                cid = str(frame.get("job_id") or "")
                                if cid in self._cancel_flags:
                                    self._cancel_flags[cid].set()
                            elif frame.get("type") == "job_dispatch":
                                jid = str(frame.get("job_id") or "")
                                att = int(frame.get("attempt") or 1)
                                dedupe_key = (jid, att)
                                if dedupe_key in self._seen_dispatches:
                                    continue
                                if len(self._seen_dispatches) > 512:
                                    self._seen_dispatches.clear()
                                self._seen_dispatches.add(dedupe_key)
                                cancel_ev = threading.Event()
                                self._cancel_flags[jid] = cancel_ev
                                loop = asyncio.get_running_loop()

                                def _send_progress(prog: dict[str, Any]) -> None:
                                    fut: Awaitable[Any] = ws.send(json.dumps(prog))
                                    asyncio.run_coroutine_threadsafe(fut, loop)

                                try:
                                    result = await loop.run_in_executor(
                                        None,
                                        lambda: handle_dispatched_frame(
                                            frame,
                                            device_id=device_id,
                                            owner_id=owner_id,
                                            memory=self.memory,
                                            emit_progress=_send_progress,
                                            should_stop=cancel_ev.is_set,
                                        ),
                                    )
                                    await ws.send(json.dumps(result))
                                finally:
                                    self._cancel_flags.pop(jid, None)
                    finally:
                        hb_task.cancel()
            except Exception as exc:
                with self._lock:
                    self._connected = False
                    self._last_error = str(exc)
                if self._stop_event.wait(backoff):
                    break
                backoff = min(backoff * 2.0, 30.0)
        with self._lock:
            self._connected = False
