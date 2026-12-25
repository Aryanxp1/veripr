from __future__ import annotations

import asyncio

from veripr.control_plane import DeviceConnectionHub


class _FakeWebSocket:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.events.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        pass


def test_ws_broadcast_denies_unknown_events_and_enforces_every_scope() -> None:
    async def _run() -> None:
        hub = DeviceConnectionHub()
        ws_owner = _FakeWebSocket()
        ws_all_scopes = _FakeWebSocket()
        ws_jobs = _FakeWebSocket()
        ws_runs = _FakeWebSocket()
        ws_notifs = _FakeWebSocket()
        ws_devs = _FakeWebSocket()

        await hub.register_client("alice", ws_owner, auth_method="session")  # type: ignore[arg-type]
        await hub.register_client(
            "alice",
            ws_all_scopes,  # type: ignore[arg-type]
            device_id="d-all",
            auth_method="device",
            scopes=["jobs:read", "runs:read", "notifications:read", "devices:read"],
        )
        await hub.register_client("alice", ws_jobs, device_id="d-jobs", auth_method="device", scopes=["jobs:read"])  # type: ignore[arg-type]
        await hub.register_client("alice", ws_runs, device_id="d-runs", auth_method="device", scopes=["runs:read"])  # type: ignore[arg-type]
        await hub.register_client("alice", ws_notifs, device_id="d-notifs", auth_method="device", scopes=["notifications:read"])  # type: ignore[arg-type]
        await hub.register_client("alice", ws_devs, device_id="d-devs", auth_method="device", scopes=["devices:read"])  # type: ignore[arg-type]

        # Unknown / unmapped event types MUST be denied to ALL scoped device tokens (fail-closed)
        await hub.broadcast_to_owner("alice", {"type": "internal_debug_dump", "secret": "xyz"})
        await hub.broadcast_to_owner("alice", {"payload": "no-type-field"})
        assert len(ws_owner.events) == 2
        for ws in (ws_all_scopes, ws_jobs, ws_runs, ws_notifs, ws_devs):
            assert ws.events == []

        # Each mapped event reaches ONLY owner session + devices with that exact scope
        await hub.broadcast_to_owner("alice", {"type": "job_update", "id": "j1"})
        await hub.broadcast_to_owner("alice", {"type": "run_update", "id": "r1"})
        await hub.broadcast_to_owner("alice", {"type": "notification", "id": "n1"})
        await hub.broadcast_to_owner("alice", {"type": "device_update", "id": "d1"})

        assert [e["type"] for e in ws_all_scopes.events] == ["job_update", "run_update", "notification", "device_update"]
        assert [e["type"] for e in ws_jobs.events] == ["job_update"]
        assert [e["type"] for e in ws_runs.events] == ["run_update"]
        assert [e["type"] for e in ws_notifs.events] == ["notification"]
        assert [e["type"] for e in ws_devs.events] == ["device_update"]

    asyncio.run(_run())
