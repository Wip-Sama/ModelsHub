"""Tests for storage backends, zero-disk streaming, ArchiveCache, and storage API routes."""

from __future__ import annotations

import ftplib
import io
import socket
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.config import HubSettings
from modelshub.storage.backends import (
    FTPStorageBackend,
    LocalDirBackend,
    build_public_url,
    normalize_posix_path,
    sanitize_remote_path,
    sha256_file,
)
from modelshub.storage.cache import ArchiveCache
from modelshub.storage.streaming import QueueStreamReader


def test_path_sanitization_and_normalization() -> None:
    assert sanitize_remote_path("/a/b\\c.txt") == "a/b/c.txt"
    assert normalize_posix_path(r".\configs\train.yaml") == "configs/train.yaml"
    assert build_public_url("https://files.example.com/proj/", "datasets/a b.tar.gz") == (
        "https://files.example.com/proj/datasets/a%20b.tar.gz"
    )
    for bad in ("", "../secret", "a/../../b", "C:/windows/win.ini", "bad\x00path"):
        with pytest.raises(ValueError):
            sanitize_remote_path(bad)


def test_queue_stream_reader_roundtrip_and_abort() -> None:
    reader = QueueStreamReader(max_chunks=4)

    def _producer() -> None:
        reader.feed(b"hello ")
        reader.feed(b"world!")
        reader.close()

    t = threading.Thread(target=_producer)
    t.start()
    assert reader.read(5) == b"hello"
    assert reader.read() == b" world!"
    t.join()

    aborted = QueueStreamReader()
    aborted.abort()
    with pytest.raises(RuntimeError):
        aborted.read(4)


def test_local_dir_backend_operations(tmp_path: Path) -> None:
    backend = LocalDirBackend(tmp_path / "store")
    src = tmp_path / "sample.bin"
    src.write_bytes(b"0123456789abcdef")
    digest = sha256_file(src)

    backend.upload_file(src, "dir/sample.bin")
    assert backend.exists("dir/sample.bin")
    assert backend.get_size("dir/sample.bin") == 16
    assert backend.list_files("dir") == ["sample.bin"]
    entries = backend.list_entries("")
    assert entries == [{"name": "dir", "is_dir": True, "size": None}]

    dl = tmp_path / "dl.bin"
    backend.download_file("dir/sample.bin", dl, expected_sha256=digest)
    assert dl.read_bytes() == b"0123456789abcdef"

    with pytest.raises(ValueError):
        backend.download_file("dir/sample.bin", tmp_path / "bad.bin", expected_sha256="deadbeef")

    backend.upload_stream(io.BytesIO(b"streamed-data"), "dir/sub/s.txt")
    assert b"".join(backend.stream_download("dir/sub/s.txt")) == b"streamed-data"

    assert backend.delete_recursive("dir") is True
    assert not backend.exists("dir/sample.bin")


def test_ftp_from_env_generic_and_aruba_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "FTP_HOST", "FTP_USER", "FTP_PASS", "FTP_PORT", "FTP_BASE_DIR", "FTP_TLS",
        "ARUBA_FTP_HOST", "ARUBA_FTP_USER", "ARUBA_FTP_PASS", "ARUBA_FTP_BASE_DIR",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("ARUBA_FTP_HOST", "ftp.aruba.test")
    monkeypatch.setenv("ARUBA_FTP_USER", "u1")
    monkeypatch.setenv("ARUBA_FTP_PASS", "p1")
    monkeypatch.setenv("ARUBA_FTP_BASE_DIR", "/legacy")
    fb = FTPStorageBackend.from_env()
    assert fb.host == "ftp.aruba.test"
    assert fb.base_dir == "/legacy"

    monkeypatch.setenv("FTP_HOST", "ftp.generic.test")
    monkeypatch.setenv("FTP_BASE_DIR", "/modern")
    fb2 = FTPStorageBackend.from_env()
    assert fb2.host == "ftp.generic.test"
    assert fb2.base_dir == "/modern"


def test_ftp_connect_prefers_ipv4_and_preserves_tls_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, str]] = []

    class FakeFTPTLS:
        def __init__(self, timeout: float = 60.0) -> None:
            self.host = ""

        def connect(self, host: str, port: int = 21, timeout: float = 60.0) -> None:
            self.host = host
            events.append(("connect", host))

        def login(self, user: str, passwd: str) -> None:
            events.append(("login_host", self.host))

        def prot_p(self) -> None:
            events.append(("prot_p", self.host))

        def set_pasv(self, val: bool) -> None:
            events.append(("pasv", str(val)))

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, family, socktype: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", 21))],
    )
    monkeypatch.setattr(ftplib, "FTP_TLS", FakeFTPTLS)

    fb = FTPStorageBackend(host="ftp.aruba.test", user="u1", password="p1", use_tls=True)
    fb._connect()
    assert events == [
        ("connect", "203.0.113.10"),
        ("login_host", "ftp.aruba.test"),
        ("prot_p", "ftp.aruba.test"),
        ("pasv", "True"),
    ]


def test_archive_cache_and_storage_routes(tmp_path: Path) -> None:
    cache = ArchiveCache(tmp_path / "cache")
    assert cache.is_cacheable("datasets/ds/batches/b0.tar.gz") is True
    assert cache.is_cacheable("feature-packs/fp/v1/data.parquet") is True
    assert cache.is_cacheable("mlflow-artifacts/1/run/weights/best.pt") is False

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "storage"),
        hub_allow_dev_auth=True,
        hub_service_token="svc-secret-token-1234",
        storage_public_base_url="https://files.example.com/proj",
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    # Zero-disk non-cacheable PUT (e.g. MLflow artifact) via service token
    hdrs = {"Authorization": "Bearer svc-secret-token-1234"}
    r_put = client.put("/api/storage/file/mlflow-artifacts/run1/model.bin", content=b"weights-data", headers=hdrs)
    assert r_put.status_code == 200
    assert r_put.json()["size_bytes"] == 12

    r_head = client.head("/api/storage/file/mlflow-artifacts/run1/model.bin", headers=hdrs)
    assert r_head.status_code == 200
    assert r_head.headers.get("content-length") == "12"

    r_get = client.get("/api/storage/file/mlflow-artifacts/run1/model.bin", headers=hdrs)
    assert r_get.status_code == 200
    assert r_get.content == b"weights-data"

    # Cacheable archive PUT populates SSD cache
    r_arc = client.put("/api/storage/file/datasets/demo/batches/b0.tar.gz", content=b"fake-tar-gz", headers=hdrs)
    assert r_arc.status_code == 200
    assert (tmp_path / "data" / "cache" / "datasets" / "demo" / "batches" / "b0.tar.gz").is_file()

    r_head_cached = client.head("/api/storage/file/datasets/demo/batches/b0.tar.gz", headers=hdrs)
    assert r_head_cached.headers.get("accept-ranges") == "bytes"

    # List entries & recursive delete
    r_entries = client.get("/api/storage/list-entries/mlflow-artifacts", headers=hdrs)
    assert r_entries.status_code == 200
    assert r_entries.json()["entries"][0]["name"] == "run1"

    r_del = client.delete("/api/storage/file/mlflow-artifacts/run1?recursive=true", headers=hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True

    # Init storage + test-write + packs (dev admin)
    assert client.post("/api/storage/test-write").json()["ok"] is True
    init_res = client.post("/api/storage/init-storage").json()
    assert init_res["ok"] is True and init_res["htaccess"] is True

    pack_res = client.post(
        "/api/packs",
        json={
            "name": "canonical",
            "version": "v1",
            "kind": "split",
            "sha256": "abc123",
            "split_hash": "abc123",
            "size_bytes": 42,
            "remote_key": "splits/canonical/v1/splits.json",
        },
    )
    assert pack_res.status_code == 200
    assert client.get("/api/packs/canonical/latest?kind=split").json()["version"] == "v1"
