"""Tests for storage test-write resilience, MLflow small-artifact caching, TTL meta cache & FTPS pooling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.config import HubSettings
from modelshub.storage.backends import FTPStorageBackend, LocalDirBackend
from modelshub.storage.cache import ArchiveCache
from modelshub.storage.meta_cache import StorageMetadataCache


def test_storage_test_write_never_500_when_backend_raises(tmp_path: Path) -> None:
    """Verify POST /api/storage/test-write returns HTTP 200 {ok: false} even if list_root_entries fails too."""

    class BrokenBackend(LocalDirBackend):
        def upload_bytes(self, data: bytes, remote_path: str) -> str:
            raise OSError("[Errno -3] Temporary failure in name resolution")

        def list_root_entries(self) -> list[str]:
            raise OSError("[Errno -3] Temporary failure in name resolution")

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_allow_dev_auth=True,
    )
    app = create_app(settings=settings, storage_backend=BrokenBackend(tmp_path / "storage"))
    client = TestClient(app)

    res = client.post("/api/storage/test-write")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is False
    assert "Temporary failure in name resolution" in body["error"]
    assert body["root_entries"] == []


def test_mlflow_small_artifact_caching_vs_large_weights(tmp_path: Path) -> None:
    """Verify small MLflow plots/YAML cache on SSD while .pt weights stay zero-disk streamed."""
    cache = ArchiveCache(tmp_path / "cache", artifact_max_file_bytes=1024)
    assert cache.is_cacheable("mlflow-artifacts/1/run1/plots/confusion_matrix.png") is True
    assert cache.is_cacheable("mlflow-artifacts/1/run1/MLmodel") is True
    assert cache.is_cacheable("mlflow-artifacts/1/run1/weights/best.pt") is False
    assert cache.is_cacheable("mlflow-artifacts/1/run1/plots/huge.png", size_bytes=2048) is False

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "storage"),
        hub_allow_dev_auth=True,
        hub_service_token="svc-cache-token-123",
        hub_artifact_cache_max_file_mb=1,
        hub_meta_cache_ttl_sec=60,
    )
    app = create_app(settings=settings)
    client = TestClient(app)
    hdrs = {"Authorization": "Bearer svc-cache-token-123"}

    # Upload small MLflow PNG -> cached on SSD
    r_put = client.put(
        "/api/storage/file/mlflow-artifacts/1/run1/plot.png",
        content=b"\x89PNG-fake-plot",
        headers=hdrs,
    )
    assert r_put.status_code == 200
    assert (tmp_path / "data" / "cache" / "mlflow-artifacts" / "1" / "run1" / "plot.png").is_file()

    # GET serves from SSD with Cache-Control header
    r_get = client.get("/api/storage/file/mlflow-artifacts/1/run1/plot.png", headers=hdrs)
    assert r_get.status_code == 200
    assert r_get.content == b"\x89PNG-fake-plot"
    assert "max-age=" in r_get.headers.get("cache-control", "")

    # Missing file returns clean 404 without double roundtrip
    r_404 = client.get("/api/storage/file/mlflow-artifacts/1/run1/missing.png", headers=hdrs)
    assert r_404.status_code == 404

    # Upload .pt weights -> NOT cached on SSD
    r_wt = client.put(
        "/api/storage/file/mlflow-artifacts/1/run1/best.pt",
        content=b"weights-bytes",
        headers=hdrs,
    )
    assert r_wt.status_code == 200
    assert not (tmp_path / "data" / "cache" / "mlflow-artifacts" / "1" / "run1" / "best.pt").exists()


def test_storage_metadata_cache_hit_and_write_invalidation() -> None:
    mc = StorageMetadataCache(ttl_seconds=60.0)
    mc.set_entries("mlflow-artifacts/1", [{"name": "run1", "is_dir": True, "size": None}])
    mc.set_size("mlflow-artifacts/1/run1/plot.png", 1234)
    assert mc.get_entries("mlflow-artifacts/1") == [{"name": "run1", "is_dir": True, "size": None}]
    assert mc.get_size("mlflow-artifacts/1/run1/plot.png") == 1234

    # Invalidating a child invalidates its size and ancestor directory listings
    mc.invalidate_path("mlflow-artifacts/1/run1/plot.png")
    assert mc.get_size("mlflow-artifacts/1/run1/plot.png") is None
    assert mc.get_entries("mlflow-artifacts/1") is None


def test_ftp_connection_pool_reuses_and_recovers_stale_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify FTPStorageBackend pools healthy connections and reconnects if NOOP fails."""
    created: list[Any] = []

    class FakeFTP:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.closed = False
            self.fail_noop = False

        def voidcmd(self, cmd: str) -> str:
            if self.fail_noop:
                raise EOFError("stale socket")
            return "200 OK"

        def cwd(self, path: str) -> str:
            return "250 OK"

        def size(self, path: str) -> int:
            return 42

        def quit(self) -> None:
            self.closed = True

        def close(self) -> None:
            self.closed = True

    fb = FTPStorageBackend(host="ftp.test", user="u", password="p", pool_size=2)

    def _fake_connect() -> Any:
        conn = FakeFTP(len(created) + 1)
        created.append(conn)
        return conn

    monkeypatch.setattr(fb, "_connect", _fake_connect)

    # First two calls reuse the exact same pooled connection (only 1 connect)
    assert fb.get_size("a.txt") == 42
    assert fb.get_size("b.txt") == 42
    assert len(created) == 1

    # Simulate server dropping idle connection -> NOOP fails -> automatically opens #2
    created[0].fail_noop = True
    assert fb.get_size("c.txt") == 42
    assert len(created) == 2
    assert created[0].closed is True

    fb.close_pool()
    assert created[1].closed is True
