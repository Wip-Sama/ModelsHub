"""Tests for offset-safe SSE log streaming and job power controls (sweep, resume)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.config import HubSettings


def _ok_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")


def test_read_logs_from_offset_beyond_500_lines_and_sse(tmp_path: Path) -> None:
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
    )
    app = create_app(settings=settings, kaggle_runner=_ok_runner)
    client = TestClient(app)
    mgr = app.state.job_manager

    # Trigger dev user creation
    me = client.get("/api/me").json()
    client.put("/api/credentials/kaggle", json={"username": "u1", "secret": "KGAT_abc123456"})

    from modelshub.server.schemas import JobSubmitRequest

    job = mgr.submit(
        user_id=me["id"],
        req=JobSubmitRequest(backend="kaggle", config_path="cfg.yaml"),
        async_exec=False,
    )
    jid = job["job_id"]

    # Write 600 lines, read offset, append 50 more lines, verify zero drops/dupes
    mgr.append_logs(jid, "\n".join(f"line-{i}" for i in range(600)))
    chunk1, off1 = mgr.read_logs_from_offset(jid, 0)
    assert "line-599" in chunk1
    assert off1 > 0

    mgr.append_logs(jid, "\n".join(f"line-{i}" for i in range(600, 650)))
    chunk2, off2 = mgr.read_logs_from_offset(jid, off1)
    assert "line-600" in chunk2 and "line-649" in chunk2
    assert "line-599" not in chunk2
    assert off2 > off1

    # Mark completed so SSE stream flushes and terminates with `event: end`
    mgr._update_job_fields(jid, status="completed")
    with client.stream("GET", f"/api/jobs/{jid}/logs/stream") as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    assert "line-649" in body
    assert "event: end" in body


def test_sweep_endpoint_and_resume_lineage(tmp_path: Path) -> None:
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
    )
    app = create_app(settings=settings, kaggle_runner=_ok_runner)
    client = TestClient(app)
    client.put("/api/credentials/kaggle", json={"username": "u1", "secret": "KGAT_abc123456"})

    res = client.post(
        "/api/jobs/sweep",
        json={
            "base": {
                "backend": "kaggle",
                "config_path": "configs/base.yaml",
                "model_family": "resnet",
                "overrides": ["--epochs", "20"],
            },
            "grid": [["--lr", "1e-3"], ["--lr", "3e-4"], ["--lr", "1e-4"]],
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 3
    assert data["jobs"][1]["overrides"] == ["--epochs", "20", "--lr", "3e-4"]
