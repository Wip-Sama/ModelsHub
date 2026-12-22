"""MLflow ArtifactRepository plugin storing artifacts on FTPS via ModelsHub (zero server disk).

Supports ``modelshub://``, ``aruba://``, and legacy ``womodels://`` artifact URIs so existing
MLflow Postgres runs continue working without migration.
"""

from __future__ import annotations

import logging
import os
import posixpath
import urllib.parse
from pathlib import Path

from mlflow.entities import FileInfo
from mlflow.store.artifact.artifact_repo import ArtifactRepository

from modelshub.storage.backends import HubHTTPSBackend, StorageBackend, normalize_posix_path

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMES = ("modelshub", "aruba", "womodels")


def parse_artifact_uri(artifact_uri: str) -> str:
    """Convert ``modelshub://<root>/<subpath>`` (or ``aruba://``, ``womodels://``) into a POSIX prefix."""
    parsed = urllib.parse.urlparse(artifact_uri)
    if parsed.scheme not in SUPPORTED_SCHEMES:
        raise ValueError(
            f"Unsupported artifact URI scheme '{parsed.scheme}' for ModelsHubArtifactRepository: {artifact_uri!r}"
        )
    parts: list[str] = []
    if parsed.netloc:
        parts.append(parsed.netloc.strip("/"))
    if parsed.path and parsed.path.strip("/"):
        parts.append(parsed.path.strip("/"))
    joined = "/".join(parts)
    return normalize_posix_path(joined) if joined else ""


def _resolve_hub_backend() -> HubHTTPSBackend:
    """Create a ``HubHTTPSBackend`` from ``HUB_URL`` and ``HUB_SERVICE_TOKEN`` / ``HUB_API_TOKEN`` / ``HUB_JOB_TOKEN``."""
    url = (os.environ.get("HUB_URL") or os.environ.get("HUB_PUBLIC_URL") or "").strip()
    token = (
        os.environ.get("HUB_SERVICE_TOKEN")
        or os.environ.get("HUB_API_TOKEN")
        or os.environ.get("HUB_JOB_TOKEN")
        or ""
    ).strip()
    public_base = (
        os.environ.get("STORAGE_PUBLIC_BASE_URL")
        or os.environ.get("ARUBA_PUBLIC_BASE_URL")
        or ""
    ).strip()
    if not (url and token):
        raise RuntimeError(
            "ModelsHubArtifactRepository requires HUB_URL (or HUB_PUBLIC_URL) and "
            "HUB_SERVICE_TOKEN (or HUB_API_TOKEN) in environment."
        )
    return HubHTTPSBackend(hub_url=url, api_token=token, public_base_url=public_base)


class ModelsHubArtifactRepository(ArtifactRepository):
    """MLflow ``ArtifactRepository`` backed by ModelsHub → FTP/FTPS (zero server disk)."""

    def __init__(
        self,
        artifact_uri: str,
        tracking_uri: str | None = None,
        registry_uri: str | None = None,
        *,
        backend: StorageBackend | None = None,
    ) -> None:
        super().__init__(artifact_uri, tracking_uri=tracking_uri, registry_uri=registry_uri)
        self._base_prefix = parse_artifact_uri(artifact_uri)
        self._backend = backend

    @property
    def backend(self) -> StorageBackend:
        if self._backend is None:
            self._backend = _resolve_hub_backend()
        return self._backend

    def _remote_path(self, rel_path: str | None = None) -> str:
        rel = normalize_posix_path(rel_path) if rel_path else ""
        if self._base_prefix and rel:
            return posixpath.join(self._base_prefix, rel)
        return self._base_prefix or rel

    def log_artifact(self, local_file: str, artifact_path: str | None = None) -> None:
        src = Path(local_file)
        if not src.is_file():
            raise FileNotFoundError(f"Local artifact not found: {local_file}")
        rel = (
            posixpath.join(normalize_posix_path(artifact_path), src.name)
            if artifact_path
            else src.name
        )
        dest = self._remote_path(rel)
        self.backend.upload_file(src, dest)
        logger.debug("Logged MLflow artifact '%s' -> modelshub://%s", src.name, dest)

    def log_artifacts(self, local_dir: str, artifact_path: str | None = None) -> None:
        root_dir = Path(local_dir)
        if not root_dir.is_dir():
            raise FileNotFoundError(f"Local artifact directory not found: {local_dir}")
        base_rel = normalize_posix_path(artifact_path) if artifact_path else ""
        for dirpath, _, filenames in os.walk(root_dir):
            rel_dir = Path(dirpath).relative_to(root_dir).as_posix()
            sub_rel = "" if rel_dir == "." else rel_dir
            for filename in sorted(filenames):
                local_file = os.path.join(dirpath, filename)
                parts = [p for p in (base_rel, sub_rel, filename) if p]
                dest = self._remote_path("/".join(parts))
                self.backend.upload_file(local_file, dest)

    def list_artifacts(self, path: str | None = None) -> list[FileInfo]:
        rel_dir = normalize_posix_path(path) if path else ""
        remote_dir = self._remote_path(rel_dir)

        entries = self.backend.list_entries(remote_dir)
        infos: list[FileInfo] = []
        for entry in entries:
            name = str(entry.get("name") or "").strip("/")
            if not name:
                continue
            is_dir = bool(entry.get("is_dir", False))
            size = entry.get("size")
            file_size = int(size) if (not is_dir and size is not None) else None
            rel_item = posixpath.join(rel_dir, name) if rel_dir else name
            infos.append(FileInfo(rel_item, is_dir, file_size))

        return sorted(infos, key=lambda info: info.path)

    def _download_file(self, remote_file_path: str, local_path: str) -> None:
        remote_full = self._remote_path(remote_file_path)
        self.backend.download_file(remote_full, local_path)

    def delete_artifacts(self, artifact_path: str | None = None) -> None:
        target = self._remote_path(artifact_path)
        if not target:
            raise ValueError("Refusing to delete empty root path on ModelsHub storage.")
        self.backend.delete_recursive(target)


def register_modelshub_artifact_repository() -> bool:
    """Programmatically register ``modelshub://``, ``aruba://``, and ``womodels://`` with MLflow."""
    try:
        from mlflow.store.artifact.artifact_repository_registry import (
            _artifact_repository_registry,
        )

        for scheme in SUPPORTED_SCHEMES:
            _artifact_repository_registry.register(scheme, ModelsHubArtifactRepository)
        logger.debug("Registered MLflow ArtifactRepository schemes: %s", ", ".join(SUPPORTED_SCHEMES))
        return True
    except Exception as exc:
        logger.debug("Could not register ModelsHub MLflow ArtifactRepository: %s", exc)
        return False


# Backward-compatible aliases
WomodelsArtifactRepository = ModelsHubArtifactRepository
register_womodels_artifact_repository = register_modelshub_artifact_repository
