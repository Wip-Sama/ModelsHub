"""Layered-batch dataset inspection routes (``GET /api/datasets`` & ``GET /api/datasets/{name}``)."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from modelshub.server.auth.deps import AuthContext, get_current_user, get_settings
from modelshub.server.config import HubSettings
from modelshub.storage.backends import StorageBackend, sanitize_remote_path
from modelshub.storage.cache import ArchiveCache

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/datasets", tags=["datasets"])


def _storage(request: Request) -> StorageBackend:
    return request.app.state.storage


def _cache(request: Request) -> ArchiveCache:
    return request.app.state.archive_cache


@router.get("")
def list_datasets(
    request: Request,
    settings: HubSettings = Depends(get_settings),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """List layered-batch datasets under ``STORAGE_DATASETS_PREFIX``."""
    storage = _storage(request)
    prefix = sanitize_remote_path(settings.storage_datasets_prefix)
    entries = storage.list_entries(prefix)
    datasets: list[dict[str, Any]] = []
    for entry in entries:
        if not entry.get("is_dir"):
            continue
        name = str(entry["name"])
        manifest_key = f"{prefix}/{name}/manifest.json"
        if not storage.exists(manifest_key):
            continue
        try:
            manifest = json.loads(storage.download_bytes(manifest_key).decode("utf-8"))
        except Exception as exc:
            logger.debug("Skipping unreadable manifest %s: %s", manifest_key, exc)
            continue
        batches = manifest.get("batches", {})
        total_bytes = sum(int(b.get("size_bytes", 0) or 0) for b in batches.values())
        datasets.append(
            {
                "name": manifest.get("dataset") or name,
                "latest": manifest.get("latest") or "-",
                "version_count": len(manifest.get("versions", {})),
                "batch_count": len(batches),
                "total_size_bytes": total_bytes,
            }
        )
    datasets.sort(key=lambda d: str(d["name"]))
    return {"datasets": datasets}


@router.get("/{dataset_name}")
def get_dataset_detail(
    dataset_name: str,
    request: Request,
    settings: HubSettings = Depends(get_settings),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """Return full ``manifest.json`` for a layered dataset annotated with SSD cache status."""
    storage = _storage(request)
    cache = _cache(request)
    prefix = sanitize_remote_path(settings.storage_datasets_prefix)
    clean_name = sanitize_remote_path(dataset_name)
    manifest_key = f"{prefix}/{clean_name}/manifest.json"
    if not storage.exists(manifest_key):
        raise HTTPException(status_code=404, detail=f"Dataset '{clean_name}' manifest not found.")
    try:
        manifest = json.loads(storage.download_bytes(manifest_key).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to parse manifest: {exc}") from exc

    batches_out: dict[str, Any] = {}
    for b_name, b_meta in (manifest.get("batches") or {}).items():
        r_key = str(b_meta.get("remote_key") or "")
        cached = bool(r_key and cache.get_if_cached(r_key) is not None)
        batches_out[b_name] = {**b_meta, "cached_on_ssd": cached}

    return {
        "dataset": manifest.get("dataset") or clean_name,
        "latest": manifest.get("latest") or "-",
        "versions": manifest.get("versions") or {},
        "batches": batches_out,
    }
