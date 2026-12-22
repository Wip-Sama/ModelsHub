"""Tests for job dispatch (Kaggle/Colab), bootstrap tickets, stop/heartbeat, admin, Telegram & CLI."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from modelshub.cli.main import app as cli_app
from modelshub.server.app import create_app
from modelshub.server.config import HubSettings
from modelshub.server.notifications.telegram import TelegramNotifier


def _fake_runner(recorded: list[list[str]]):
    def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    return _run


def test_job_lifecycle_kaggle_colab_admin_and_telegram(tmp_path: Path) -> None:
    recorded_kaggle: list[list[str]] = []
    recorded_colab: list[list[str]] = []

    sent_tg: list[tuple[str, str]] = []

    class DummyTelegram(TelegramNotifier):
        def send_message(self, chat_id: str, text: str) -> dict[str, Any]:
            sent_tg.append((chat_id, text))
            return {"ok": True, "chat_id": chat_id}

    settings = HubSettings(
        hub_project_name="TestProject Hub",
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
        hub_public_url="https://hub.test.local",
        repo_url="https://github.com/org/repo.git",
        telegram_bot_token="123456:fake-token",
        telegram_default_chat_id="-100123",
    )
    notifier = DummyTelegram(
        project_name=settings.hub_project_name,
        bot_token=settings.telegram_bot_token,
        default_chat_id=settings.telegram_default_chat_id,
        hub_public_url=settings.normalized_public_url,
    )
    app = create_app(
        settings=settings,
        telegram_notifier=notifier,
        kaggle_runner=_fake_runner(recorded_kaggle),
        colab_runner=_fake_runner(recorded_colab),
    )
    client = TestClient(app)

    # Check dynamic auth config branding
    cfg = client.get("/api/auth/config").json()
    assert cfg["project_name"] == "TestProject Hub"
    assert cfg["dev_auth_enabled"] is True

    # Store encrypted Kaggle + Colab credentials (secrets never returned)
    r_k = client.put("/api/credentials/kaggle", json={"username": "alice", "secret": "KGAT_secret123456"})
    assert r_k.status_code == 200
    assert "KGAT_secret123456" not in r_k.text

    r_c = client.put(
        "/api/credentials/colab",
        json={"username": "adc", "adc_json": {"client_id": "cid-123456789", "refresh_token": "rt-987654321"}},
    )
    assert r_c.status_code == 200

    # Submit Kaggle dataset-mode job synchronously via JobManager to verify ticket & heartbeat
    mgr = app.state.job_manager
    me = client.get("/api/me").json()
    from modelshub.server.schemas import JobSubmitRequest

    job = mgr.submit(
        user_id=me["id"],
        req=JobSubmitRequest(
            backend="kaggle",
            config_path="configs/yolo.yaml",
            dataset_spec="webtoon@latest",
            runner_mode="dataset",
            model_family="yolo26",
        ),
        async_exec=False,
    )
    assert job["status"] == "submitted_to_kaggle"
    assert job["kaggle_slot"] == "alice/modelshub-train-slot1"
    assert any(cmd[:3] == ["kaggle", "kernels", "push"] for cmd in recorded_kaggle)

    # Single-use bootstrap ticket redemption
    ticket = mgr.issue_bootstrap_ticket(job["job_id"], me["id"])
    r_boot1 = client.post("/api/jobs/redeem-bootstrap", json={"ticket": ticket})
    assert r_boot1.status_code == 200
    job_jwt = r_boot1.json()["env"]["HUB_JOB_TOKEN"]
    # Second redemption must fail
    assert client.post("/api/jobs/redeem-bootstrap", json={"ticket": ticket}).status_code == 401

    # Post heartbeat with summary metrics using job JWT
    r_hb = client.post(
        f"/api/jobs/{job['job_id']}/heartbeat",
        json={"status": "completed", "summary_metrics": {"metrics": {"val_loss": 0.042}}},
        headers={"Authorization": f"Bearer {job_jwt}"},
    )
    assert r_hb.status_code == 200
    assert r_hb.json()["status"] == "completed"

    # Leaderboard returns completed job with numeric metrics
    lb = client.get("/api/leaderboard").json()
    assert lb["count"] == 1
    assert lb["entries"][0]["metrics"]["val_loss"] == 0.042

    # Colab job executes and always calls `colab stop` in finally
    colab_job = mgr.submit(
        user_id=me["id"],
        req=JobSubmitRequest(
            backend="colab",
            gpu="L4",
            config_path="configs/vae.yaml",
            gdrive_cache_dir="/content/drive/MyDrive/cache",
        ),
        async_exec=False,
    )
    assert colab_job["status"] == "completed"
    assert any("new" in cmd for cmd in recorded_colab)
    assert any("exec" in cmd for cmd in recorded_colab)
    assert any("stop" in cmd for cmd in recorded_colab)

    # Admin console overview & self-demotion protection
    ov = client.get("/api/admin/overview").json()
    assert ov["system"]["project_name"] == "TestProject Hub"
    assert client.patch(f"/api/admin/users/{me['id']}/role", json={"role": "member"}).status_code == 400

    # Admin Telegram test
    tg_res = client.post("/api/admin/telegram/test").json()
    assert tg_res["ok"] is True
    assert len(sent_tg) >= 1


def test_cli_help_and_subcommands() -> None:
    runner = CliRunner()
    res = runner.invoke(cli_app, ["--help"])
    assert res.exit_code == 0
    for cmd in ("auth", "creds", "dataset", "pack", "model", "submit", "doctor", "speedtest"):
        assert cmd in res.output
