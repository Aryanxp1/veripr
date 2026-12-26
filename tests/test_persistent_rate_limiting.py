from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from veripr.security import SQLiteRateLimiter
from veripr.server import create_app


def test_sqlite_rate_limiter_persists_across_restarts_and_bounds_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VERIPR_DISABLE_RATE_LIMIT", raising=False)
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_RATE_LIMIT_AUTH", "2")
    db = tmp_path / "rl.db"

    app1 = create_app(db_path=db)
    c1 = TestClient(app1)
    assert c1.post("/api/auth/login", json={"token": "wrong"}).status_code == 401
    assert c1.post("/api/auth/login", json={"token": "wrong"}).status_code == 401

    # Simulate complete process restart with a brand-new FastAPI app pointing at the same SQLite DB
    app2 = create_app(db_path=db)
    c2 = TestClient(app2)
    r3 = c2.post("/api/auth/login", json={"token": "wrong"})
    assert r3.status_code == 429
    assert int(r3.headers.get("Retry-After", "0")) >= 1

    # Bounded storage check
    lim = SQLiteRateLimiter(db, max_rows=200)
    for i in range(250):
        lim.check(f"k-{i}", "mutation", limit=10, window_s=60.0)
    lim.prune_expired(max_age_s=3600.0)
    assert lim.row_count() <= 200
