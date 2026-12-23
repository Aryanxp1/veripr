from __future__ import annotations

import asyncio
import json
import threading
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
from .sandbox import verify_patch_in_sandbox
from .secret_store import EncryptedSecretStore

_ALLOWED_JOB_TYPES = {"review_local", "verify_sandbox", "decision", "apply_patch"}
_FORBIDDEN_PAYLOAD_KEYS = {"command", "shell", "cmd", "script", "exec", "powershell", "bash"}


def to_device_ws_url(cloud_url: str) -> str:
    parsed = urlparse(cloud_url.strip().rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = f"{parsed.path.rstrip('/')}/api/cloud/ws/device"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


def handle_dispatched_frame(
    frame: dict[str, Any],
    *,
    device_id: str,
    owner_id: str,
    memory: VeriPRMemoryStore,
    config_path: str | None = None,
    emit_progress: Callable[[dict[str, Any]], None] | None = None,
    agent_factory: Callable[[str | None], VeriPRAgent] | None = None,
) -> dict[str, Any]:
    """
    Execute a single strict-allowlisted job dispatched from the Cloud Control Plane.
    Enforces allowed_repos, rejects unknown types / shell keys, and NEVER overrides fail-closed patch verification.
    """
    job_id = str(frame.get("job_id") or "")
    job_type = str(frame.get("job_type") or "")
    payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}

    if any(k in payload for k in _FORBIDDEN_PAYLOAD_KEYS):
        return WsJobErrorFrame(
            job_id=job_id,
            code="forbidden_payload",
            error="Arbitrary shell or command execution payloads are strictly forbidden.",
        ).model_dump()

    if job_type not in _ALLOWED_JOB_TYPES:
        return WsJobErrorFrame(
            job_id=job_id,
            code="unsupported_job_type",
            error=f"Job type {job_type!r} is not allowed on local desktop bridge.",
        ).model_dump()

    cfg = load_desktop_config(config_path)
    allowed_repos = list(cfg.get("allowed_repos") or [])

    try:
        if job_type == "review_local":
            repo_path_raw = str(payload.get("repo_path") or "").strip()
            pr_ref_raw = payload.get("pr_ref") or None
            resolved_dir, resolved_pr, is_remote = resolve_target_input(repo_path_raw, pr_ref=pr_ref_raw)
            if not is_remote and not is_repo_path_allowed(str(resolved_dir), allowed_repos):
                return WsJobErrorFrame(
                    job_id=job_id,
                    code="repo_not_allowed",
                    error=f"Repository path {resolved_dir} is not in desktop allowed_repos.",
                ).model_dump()
            model = payload.get("model") or None
            mode = str(payload.get("mode") or "auto")
            eff_mode = "auto" if (is_remote and mode in ("workspace", "staged")) else mode
            agent = agent_factory(model) if agent_factory else VeriPRAgent(model=model, memory=memory)

            def _on_ev(ev: dict[str, Any]) -> None:
                if emit_progress:
                    emit_progress(
                        WsJobProgressFrame(
                            job_id=job_id,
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
            )
            synced = build_minimal_synced_run(run, device_id=device_id)
            return WsJobResultFrame(
                job_id=job_id,
                ok=True,
                message=f"Review completed: {synced.verified_count} verified, {synced.quarantined_count} quarantined.",
                synced_run=synced,
            ).model_dump()

        if job_type == "verify_sandbox":
            run_id = str(payload.get("run_id") or "")
            finding_id = str(payload.get("finding_id") or "")
            run = memory.get_run(run_id, owner_id=owner_id) or memory.get_run(run_id, owner_id="local")
            if run is None:
                return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Run {run_id} not found.").model_dump()
            finding = next((f for f in run.findings if f.id == finding_id), None)
            if finding is None:
                return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Finding {finding_id} not found.").model_dump()
            res = verify_patch_in_sandbox(run.repo_path, finding)
            finding.sandbox_verification = res
            memory.save_run(run)
            synced = build_minimal_synced_run(run, device_id=device_id)
            return WsJobResultFrame(
                job_id=job_id,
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
            if decision not in {"approved", "rejected"}:
                return WsJobErrorFrame(job_id=job_id, code="invalid_decision", error=f"Invalid decision: {decision!r}").model_dump()
            run = memory.get_run(run_id, owner_id=owner_id) or memory.get_run(run_id, owner_id="local")
            if run is None:
                return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Run {run_id} not found.").model_dump()
            finding = next((f for f in run.findings if f.id == finding_id), None)
            if finding is None:
                return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Finding {finding_id} not found.").model_dump()
            finding.human_decision = decision  # type: ignore[assignment]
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
                ok=True,
                message=f"Recorded decision '{decision}' for {finding_id}.",
                synced_run=synced,
            ).model_dump()

        # job_type == "apply_patch": ALWAYS fail-closed, NEVER allow remote unverified override.
        run_id = str(payload.get("run_id") or "")
        finding_id = str(payload.get("finding_id") or "")
        if payload.get("allow_unverified_override"):
            return WsJobErrorFrame(
                job_id=job_id,
                code="override_forbidden",
                error="Unverified patch overrides are strictly forbidden over the remote device bridge.",
            ).model_dump()
        run = memory.get_run(run_id, owner_id=owner_id) or memory.get_run(run_id, owner_id="local")
        if run is None:
            return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Run {run_id} not found.").model_dump()
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            return WsJobErrorFrame(job_id=job_id, code="not_found", error=f"Finding {finding_id} not found.").model_dump()
        ok, msg = apply_approved_patch(
            run.repo_path,
            finding,
            allow_unverified_override=False,
        )
        if not ok:
            return WsJobErrorFrame(job_id=job_id, code="patch_refused", error=msg).model_dump()
        finding.human_decision = "applied"
        memory.save_run(run)
        synced = build_minimal_synced_run(run, device_id=device_id)
        return WsJobResultFrame(
            job_id=job_id,
            ok=True,
            message=msg,
            synced_run=synced,
        ).model_dump()
    except Exception as exc:
        return WsJobErrorFrame(job_id=job_id, code="execution_error", error=str(exc)).model_dump()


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
                            if frame.get("type") == "job_dispatch":
                                loop = asyncio.get_running_loop()

                                def _send_progress(prog: dict[str, Any]) -> None:
                                    fut: Awaitable[Any] = ws.send(json.dumps(prog))
                                    asyncio.run_coroutine_threadsafe(fut, loop)

                                result = await loop.run_in_executor(
                                    None,
                                    lambda: handle_dispatched_frame(
                                        frame,
                                        device_id=device_id,
                                        owner_id=owner_id,
                                        memory=self.memory,
                                        emit_progress=_send_progress,
                                    ),
                                )
                                await ws.send(json.dumps(result))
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
