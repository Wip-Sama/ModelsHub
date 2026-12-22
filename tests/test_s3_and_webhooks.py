"""Tests for S3StorageBackend and multi-channel Discord / Generic HMAC Webhook notifications."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.config import HubSettings
from modelshub.server.notifications.dispatcher import NotificationDispatcher
from modelshub.server.notifications.telegram import TelegramNotifier
from modelshub.server.notifications.webhooks import (
    DiscordWebhookNotifier,
    GenericWebhookNotifier,
    compute_webhook_signature,
)
from modelshub.storage.s3 import S3StorageBackend


class _FakeS3Client:
    """Minimal in-memory boto3 S3 client stub for deterministic unit testing."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.objects[Key] = bytes(Body)

    def upload_fileobj(self, fileobj: Any, bucket: str, key: str) -> None:
        self.objects[key] = fileobj.read()

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            err = RuntimeError("NoSuchKey")
            err.response = {"Error": {"Code": "NoSuchKey"}}  # type: ignore[attr-defined]
            raise err
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise RuntimeError("404")
        return {"ContentLength": len(self.objects[Key])}

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str = "", Delimiter: str = "", **kwargs: Any
    ) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        common_prefixes: set[str] = set()
        for k, data in sorted(self.objects.items()):
            if not k.startswith(Prefix):
                continue
            rest = k[len(Prefix) :]
            if Delimiter and Delimiter in rest:
                sub = rest.split(Delimiter, 1)[0]
                common_prefixes.add(f"{Prefix}{sub}{Delimiter}")
            else:
                contents.append({"Key": k, "Size": len(data)})
        return {
            "Contents": contents,
            "CommonPrefixes": [{"Prefix": p} for p in sorted(common_prefixes)],
            "IsTruncated": False,
        }

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop(Key, None)

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> None:
        for obj in Delete.get("Objects", []):
            self.objects.pop(obj["Key"], None)


def test_s3_storage_backend_crud_and_streaming(tmp_path: Path) -> None:
    fake = _FakeS3Client()
    s3 = S3StorageBackend(bucket="my-bucket", prefix="proj", s3_client=fake)

    s3.upload_bytes(b"hello-s3", "datasets/demo/manifest.json")
    assert s3.exists("datasets/demo/manifest.json")
    assert s3.get_size("datasets/demo/manifest.json") == 8
    assert s3.download_bytes("datasets/demo/manifest.json") == b"hello-s3"

    s3.upload_stream(io.BytesIO(b"streamed-weights"), "datasets/demo/batches/b0.tar.gz")
    entries = s3.list_entries("datasets/demo")
    assert {"name": "batches", "is_dir": True, "size": None} in entries
    assert {"name": "manifest.json", "is_dir": False, "size": 8} in entries

    dl = tmp_path / "b0.tar.gz"
    s3.download_file("datasets/demo/batches/b0.tar.gz", dl)
    assert dl.read_bytes() == b"streamed-weights"

    assert s3.delete_recursive("datasets/demo") is True
    assert not s3.exists("datasets/demo/manifest.json")
    assert not s3.exists("datasets/demo/batches/b0.tar.gz")


def test_discord_and_generic_hmac_webhooks_and_dispatcher(tmp_path: Path) -> None:
    captured: list[tuple[str, dict[str, str], bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append((str(request.url), dict(request.headers), request.content))
        return httpx.Response(204)

    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    discord = DiscordWebhookNotifier(
        project_name="DemoHub",
        default_webhook_url="https://discord.mock/api/webhooks/1/abc",
        hub_public_url="https://hub.example.com",
        http_client=mock_client,
    )
    webhook = GenericWebhookNotifier(
        project_name="DemoHub",
        default_webhook_url="https://hooks.mock/events",
        webhook_secret="hmac-secret-key",
        hub_public_url="https://hub.example.com",
        http_client=mock_client,
    )
    dispatcher = NotificationDispatcher(
        telegram=TelegramNotifier(),
        discord=discord,
        webhook=webhook,
    )

    job = {
        "job_id": "kaggle-1",
        "status": "completed",
        "model_family": "yolo26",
        "backend": "kaggle",
        "gpu": "2xT4",
        "author_name": "Alice",
        "git_branch": "main",
        "summary_metrics": {"metrics": {"mAP50": 0.912}},
    }
    results = dispatcher.notify_job_event("complete", job, {}, async_send=False)
    assert len(results) == 2
    assert all(r["ok"] for r in results)

    # Verify HMAC signature on generic webhook call
    _, hdrs, body = captured[1]
    assert hdrs["x-modelshub-signature"] == compute_webhook_signature("hmac-secret-key", body)

    # Verify /api/notifications/status endpoint
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
        discord_webhook_url="https://discord.mock/hook",
        webhook_url="https://hooks.mock/evt",
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    st = client.get("/api/notifications/status").json()
    assert st["discord"]["server_default_configured"] is True
    assert st["webhook"]["server_default_configured"] is True
