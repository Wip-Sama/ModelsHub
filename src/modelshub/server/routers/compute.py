"""Overview, per-user Kaggle/Colab quota, Colab teardown, and speedtest diagnostic routes."""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from modelshub import __version__
from modelshub.server.auth.deps import AuthContext, get_current_user, get_settings
from modelshub.server.compute.manager import JobManager
from modelshub.server.config import HubSettings
from modelshub.server.db import utc_now_iso
from modelshub.storage.backends import StorageBackend
from modelshub.storage.cache import ArchiveCache

logger = logging.getLogger(__name__)
router = APIRouter(tags=["compute"])


def _manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _storage(request: Request) -> StorageBackend:
    return request.app.state.storage


def _cache(request: Request) -> ArchiveCache:
    return request.app.state.archive_cache


@router.get("/api/compute/quota")
def compute_quota(
    request: Request,
    kaggle_slug: str | None = None,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    mgr = _manager(request)

    kaggle_creds = mgr.get_user_credential(user.user_id, "kaggle")
    kaggle_info: dict[str, Any] = {"configured": bool(kaggle_creds)}
    if kaggle_creds:
        username = str(kaggle_creds.get("username") or "user")
        slug = kaggle_slug or mgr.kaggle.slot_slug(username, 1)
        try:
            kaggle_info.update(mgr.kaggle.kernel_status(user.user_id, kaggle_creds, slug))
        except Exception as exc:
            kaggle_info["error"] = str(exc)

    colab_creds = mgr.get_user_credential(user.user_id, "colab")
    colab_info: dict[str, Any] = {"configured": bool(colab_creds)}
    if colab_creds:
        try:
            colab_info.update(mgr.colab.usage(user.user_id, colab_creds))
        except Exception as exc:
            colab_info["error"] = str(exc)

    return {"user_id": user.user_id, "kaggle": kaggle_info, "colab": colab_info}


@router.post("/api/compute/colab/stop-all")
def colab_stop_all(
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    mgr = _manager(request)
    creds = mgr.get_user_credential(user.user_id, "colab")
    if not creds:
        raise HTTPException(
            status_code=400, detail="Colab ADC credentials are not configured for your account."
        )
    return mgr.colab.stop_all(user.user_id, creds)


@router.get("/api/compute/kaggle/logs")
def kaggle_logs(
    request: Request,
    slug: str | None = None,
    tail_chars: int = 8000,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    mgr = _manager(request)
    creds = mgr.get_user_credential(user.user_id, "kaggle")
    if not creds:
        raise HTTPException(
            status_code=400, detail="Kaggle credentials are not configured for your account."
        )
    username = str(creds.get("username") or "user")
    target_slug = slug or mgr.kaggle.slot_slug(username, 1)
    return mgr.kaggle.kernel_logs(user.user_id, creds, target_slug, tail_chars=tail_chars)


@router.get("/api/overview")
def overview(
    request: Request,
    backend: str | None = None,
    status: str | None = None,
    limit: int = 15,
    user: AuthContext = Depends(get_current_user),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    mgr = _manager(request)
    storage = _storage(request)
    cache_info = _cache(request).status()
    total_jobs, recent_jobs = mgr.list_jobs(backend=backend, status=status, limit=limit)

    kaggle_creds = mgr.get_user_credential(user.user_id, "kaggle")
    colab_creds = mgr.get_user_credential(user.user_id, "colab")
    mlflow_creds = mgr.get_user_credential(user.user_id, "mlflow")

    return {
        "service": "modelshub",
        "project_name": settings.hub_project_name,
        "version": __version__,
        "status": "ok",
        "timestamp_utc": utc_now_iso(),
        "user": {
            "id": user.user_id,
            "display_name": user.display_name,
            "email": user.email,
            "role": user.role,
            "auth_method": user.auth_method,
        },
        "mlflow_uri": settings.mlflow_tracking_uri,
        "storage": {
            "base_dir": getattr(storage, "base_dir", str(getattr(storage, "root", ""))),
            "public_base_url": settings.effective_public_base_url,
            "prefixes": {
                "datasets": settings.storage_datasets_prefix,
                "splits": settings.storage_splits_prefix,
                "feature_packs": settings.storage_feature_packs_prefix,
                "runs": settings.storage_runs_prefix,
                "checkpoints": settings.storage_checkpoints_prefix,
            },
            **cache_info,
        },
        "credentials_summary": {
            "kaggle": bool(kaggle_creds),
            "colab": bool(colab_creds),
            "mlflow": bool(mlflow_creds),
        },
        "total_matching_jobs": total_jobs,
        "recent_jobs": recent_jobs,
    }


@router.put("/api/diag/speedtest/upload")
async def diag_speedtest_upload(
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    t0 = time.monotonic()
    total = 0
    async for chunk in request.stream():
        if chunk:
            total += len(chunk)
    elapsed = max(1e-6, time.monotonic() - t0)
    mb_per_sec = (total / (1024 * 1024)) / elapsed
    return {
        "bytes_received": total,
        "elapsed_sec": round(elapsed, 3),
        "mb_per_sec": round(mb_per_sec, 2),
        "mbps": round(mb_per_sec * 8.0, 2),
    }


@router.get("/api/diag/speedtest/download")
def diag_speedtest_download(
    size_mb: int = 10,
    user: AuthContext = Depends(get_current_user),
) -> StreamingResponse:
    clamped_mb = max(1, min(100, int(size_mb)))
    chunk = b"\x00" * (1024 * 1024)

    def _gen():
        for _ in range(clamped_mb):
            yield chunk

    return StreamingResponse(
        _gen(),
        media_type="application/octet-stream",
        headers={"Content-Length": str(clamped_mb * 1024 * 1024)},
    )


@router.post("/api/diag/speedtest/storage")
@router.post("/api/diag/speedtest/aruba")
def diag_speedtest_storage(
    request: Request,
    size_mb: int = 5,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    storage = _storage(request)
    clamped_mb = max(1, min(50, int(size_mb)))
    probe_key = f"_probe/speedtest_{secrets.token_hex(4)}.bin"
    payload = b"\x55" * (clamped_mb * 1024 * 1024)
    try:
        t0 = time.monotonic()
        storage.upload_bytes(payload, probe_key)
        ul_sec = max(1e-6, time.monotonic() - t0)

        t1 = time.monotonic()
        downloaded = storage.download_bytes(probe_key)
        dl_sec = max(1e-6, time.monotonic() - t1)

        storage.delete_file(probe_key)
        ul_mb_s = clamped_mb / ul_sec
        dl_mb_s = (len(downloaded) / (1024 * 1024)) / dl_sec
        return {
            "ok": True,
            "size_mb": clamped_mb,
            "upload_mb_per_sec": round(ul_mb_s, 2),
            "upload_mbps": round(ul_mb_s * 8.0, 2),
            "download_mb_per_sec": round(dl_mb_s, 2),
            "download_mbps": round(dl_mb_s * 8.0, 2),
        }
    except Exception as exc:
        logger.warning("Storage speedtest failed: %s", exc)
        try:
            storage.delete_file(probe_key)
        except Exception:
            pass
        return {"ok": False, "error": str(exc)}
