"""Tests for ArchiveCache LRU eviction and automated maintenance cycles."""

from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.config import HubSettings
from modelshub.server.maintenance import run_maintenance_cycle
from modelshub.storage.cache import ArchiveCache


def test_archive_cache_lru_eviction_and_stale_parts(tmp_path: Path) -> None:
    cache = ArchiveCache(tmp_path / "cache", max_bytes=250)

    def _put(rel: str, size: int, mtime_offset: float) -> Path:
        tmp = cache.stage_temp_path(rel)
        tmp.write_bytes(b"x" * size)
        dest = cache.commit(tmp, rel)
        ts = time.time() - mtime_offset
        os.utime(dest, (ts, ts))
        return dest

    p1 = _put("datasets/d/batches/b1.tar.gz", 100, 300)
    p2 = _put("datasets/d/batches/b2.tar.gz", 100, 200)

    # Touch p1 via cache hit so p2 becomes the LRU entry
    assert cache.get_if_cached("datasets/d/batches/b1.tar.gz") == p1

    # Add stale .part file
    stale = cache.stage_temp_path("datasets/d/batches/orphan.tar.gz")
    stale.write_bytes(b"partial")
    old_ts = time.time() - 7200
    os.utime(stale, (old_ts, old_ts))

    # Committing p3 (100B) pushes total to 300B > 250B -> evicts p2 (oldest) and stale .part
    p3 = _put("datasets/d/batches/b3.tar.gz", 100, 0)
    assert p1.is_file()
    assert p3.is_file()
    assert not p2.is_file()
    assert not stale.is_file()

    st = cache.status()
    assert st["max_cache_mb"] is not None
    assert st["utilization_pct"] is not None


def test_maintenance_cycle_and_admin_endpoint(tmp_path: Path) -> None:
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
        hub_log_retention_days=7,
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    db = app.state.db

    me = client.get("/api/me").json()
    # Insert an expired session & an expired bootstrap ticket
    db.execute(
        "INSERT INTO sessions (id, user_id, token_hash, expires_at, created_at) VALUES ('s1', ?, 'h1', ?, '2020-01-01')",
        (me["id"], time.time() - 100),
    )
    db.execute(
        "INSERT INTO bootstrap_tickets (ticket_hash, job_id, user_id, expires_at, created_at) VALUES ('t1', 'j1', ?, ?, '2020-01-01')",
        (me["id"], time.time() - 100),
    )

    # Create an old finished log file (10 days old)
    logs_dir = settings.hub_data_dir / "logs"
    old_log = logs_dir / "finished-old-job.log"
    old_log.write_text("old log", encoding="utf-8")
    old_ts = time.time() - (10 * 86400)
    os.utime(old_log, (old_ts, old_ts))

    res = client.post("/api/admin/maintenance/run")
    assert res.status_code == 200
    body = res.json()
    assert body["purged_sessions"] == 1
    assert body["purged_tickets"] == 1
    assert body["pruned_logs"] == 1
    assert not old_log.exists()

    # Second run is a clean no-op
    res2 = run_maintenance_cycle(
        db=db,
        archive_cache=app.state.archive_cache,
        logs_dir=logs_dir,
        log_retention_days=7,
    )
    assert res2["purged_sessions"] == 0
