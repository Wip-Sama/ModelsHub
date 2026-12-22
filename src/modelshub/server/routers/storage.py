"""Storage bridge (zero-disk streaming + SSD archive cache), folder init, and Pack/Split registry."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from modelshub.server.auth.deps import (
    AuthContext,
    get_current_actor_allow_job,
    get_current_user,
    get_db,
    get_settings,
    require_scope,
)
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase, utc_now_iso
from modelshub.server.schemas import PackRegisterRequest, PackResponse
from modelshub.storage.backends import (
    StorageBackend,
    build_public_url,
    init_project_folders,
    sanitize_remote_path,
)
from modelshub.storage.cache import ArchiveCache
from modelshub.storage.meta_cache import StorageMetadataCache
from modelshub.storage.streaming import QueueStreamReader

logger = logging.getLogger(__name__)
router = APIRouter(tags=["storage"])


def _storage(request: Request) -> StorageBackend:
    return request.app.state.storage


def _cache(request: Request) -> ArchiveCache:
    return request.app.state.archive_cache


def _meta_cache(request: Request) -> StorageMetadataCache:
    mc: StorageMetadataCache | None = getattr(request.app.state, "meta_cache", None)
    if mc is None:
        mc = StorageMetadataCache(ttl_seconds=0.0)
        request.app.state.meta_cache = mc
    return mc


def _safe_list_root_entries(storage: StorageBackend) -> list[str]:
    try:
        return storage.list_root_entries()
    except Exception as exc:
        logger.debug("Could not list storage root entries: %s", exc)
        return []


def _enforce_storage_access(
    actor: AuthContext,
    settings: HubSettings,
    clean_path: str,
    *,
    write: bool,
) -> None:
    if not actor.is_job_token:
        required = "storage:write" if write else "read"
        if not actor.has_scope(required):
            raise HTTPException(status_code=403, detail=f"Missing required scope: {required}")
        return

    runs_prefix = sanitize_remote_path(settings.storage_runs_prefix)
    ckpts_prefix = sanitize_remote_path(settings.storage_checkpoints_prefix)
    job_write_prefixes = (
        f"{runs_prefix}/{actor.job_id}/",
        f"{ckpts_prefix}/{actor.job_id}/",
    )
    if write:
        if not clean_path.startswith(job_write_prefixes):
            raise HTTPException(
                status_code=403,
                detail=f"Job token may only write under '{runs_prefix}/{actor.job_id}/' or '{ckpts_prefix}/{actor.job_id}/'.",
            )
        return

    allowed_read_prefixes = (
        f"{sanitize_remote_path(settings.storage_feature_packs_prefix)}/",
        f"{sanitize_remote_path(settings.storage_splits_prefix)}/",
        f"{sanitize_remote_path(settings.storage_datasets_prefix)}/",
        f"{runs_prefix}/",
        f"{ckpts_prefix}/",
    )
    if clean_path and not clean_path.startswith(allowed_read_prefixes):
        raise HTTPException(status_code=403, detail="Job token cannot read outside project prefixes.")


def _serialize_pack(row: dict[str, Any]) -> PackResponse:
    return PackResponse(
        id=row["id"],
        name=row["name"],
        version=row["version"],
        kind=row["kind"],
        sha256=row["sha256"],
        split_hash=row["split_hash"],
        size_bytes=int(row["size_bytes"] or 0),
        remote_key=row["remote_key"],
        public_url=row["public_url"],
        metadata=json.loads(row["metadata_json"] or "{}"),
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


@router.head("/api/storage/file/{remote_path:path}")
def storage_head(
    remote_path: str,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
) -> Response:
    try:
        clean = sanitize_remote_path(remote_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, clean, write=False)

    cached = _cache(request).get_if_cached(clean)
    if cached is not None:
        return Response(
            status_code=200,
            headers={
                "Content-Length": str(cached.stat().st_size),
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=300",
            },
        )

    meta = _meta_cache(request)
    cached_size = meta.get_size(clean)
    if cached_size is not None:
        return Response(status_code=200, headers={"Content-Length": str(cached_size)})

    storage = _storage(request)
    size = storage.get_size(clean)
    if size is None:
        if not storage.exists(clean):
            raise HTTPException(status_code=404, detail="File not found")
        return Response(status_code=200)
    meta.set_size(clean, size)
    return Response(status_code=200, headers={"Content-Length": str(size)})


@router.get("/api/storage/file/{remote_path:path}")
def storage_get(
    remote_path: str,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
):
    try:
        clean = sanitize_remote_path(remote_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, clean, write=False)

    cache = _cache(request)
    cached = cache.get_if_cached(clean)
    if cached is not None:
        return FileResponse(
            path=str(cached),
            filename=os.path.basename(clean),
            media_type="application/octet-stream",
            headers={"Cache-Control": "private, max-age=300"},
        )

    storage = _storage(request)
    stream_iter = iter(storage.stream_download(clean))
    try:
        first_chunk = next(stream_iter)
    except StopIteration:
        first_chunk = b""
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"Not found: {clean}") from exc

    is_archive = cache.is_archive_cacheable(clean)
    cacheable = is_archive or cache.is_small_artifact_cacheable(clean)
    max_cache_size = None if is_archive else cache.artifact_max_file_bytes

    def _stream():
        tmp_cache = None
        out_fp = None
        written_bytes = 0
        cache_aborted = False
        try:
            if cacheable:
                tmp_cache = cache.stage_temp_path(clean)
                out_fp = open(tmp_cache, "wb")

            def _emit(chunk: bytes) -> bytes:
                nonlocal out_fp, written_bytes, cache_aborted
                if out_fp is not None and not cache_aborted:
                    written_bytes += len(chunk)
                    if max_cache_size is not None and written_bytes > max_cache_size:
                        cache_aborted = True
                        out_fp.close()
                        out_fp = None
                        if tmp_cache is not None and tmp_cache.exists():
                            tmp_cache.unlink(missing_ok=True)
                    else:
                        out_fp.write(chunk)
                return chunk

            if first_chunk:
                yield _emit(first_chunk)
            for chunk in stream_iter:
                if chunk:
                    yield _emit(chunk)
            if out_fp is not None and tmp_cache is not None and not cache_aborted:
                out_fp.close()
                out_fp = None
                cache.commit(tmp_cache, clean)
        finally:
            if out_fp is not None:
                out_fp.close()
            if tmp_cache is not None and tmp_cache.exists():
                tmp_cache.unlink(missing_ok=True)

    return StreamingResponse(
        _stream(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{os.path.basename(clean)}"'},
    )


@router.put("/api/storage/file/{remote_path:path}")
async def storage_put(
    remote_path: str,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean = sanitize_remote_path(remote_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, clean, write=True)

    storage = _storage(request)
    cache = _cache(request)
    meta = _meta_cache(request)
    public_url = build_public_url(settings.effective_public_base_url, clean)

    content_len_hdr = request.headers.get("content-length")
    declared_size = int(content_len_hdr) if (content_len_hdr and content_len_hdr.isdigit()) else None

    # Zero-disk RAM-pipe streaming for non-cacheable files (weights, checkpoints, oversized artifacts)
    if not cache.is_cacheable(clean, size_bytes=declared_size):
        reader = QueueStreamReader(max_chunks=8)
        upload_error: list[BaseException] = []

        def _upload_worker() -> None:
            try:
                storage.upload_stream(reader, clean)
            except BaseException as exc:
                upload_error.append(exc)
                reader.abort()

        worker = threading.Thread(target=_upload_worker, name="hub-stream-upload", daemon=True)
        worker.start()
        total_bytes = 0
        try:
            async for chunk in request.stream():
                if upload_error:
                    raise upload_error[0]
                if chunk:
                    total_bytes += len(chunk)
                    await asyncio.to_thread(reader.feed, chunk)
            await asyncio.to_thread(reader.close)
            await asyncio.to_thread(worker.join)
            if upload_error:
                raise upload_error[0]
            meta.invalidate_path(clean)
            meta.set_size(clean, total_bytes)
            return {"ok": True, "path": clean, "public_url": public_url, "size_bytes": total_bytes}
        except Exception as exc:
            reader.abort()
            await asyncio.to_thread(worker.join, 5.0)
            logger.exception("Zero-disk streaming upload failed for %s: %s", clean, exc)
            raise HTTPException(status_code=502, detail=f"Storage upload failed: {exc}") from exc

    # Write-through SSD cache path for immutable dataset/pack archives & small MLflow artifacts
    settings.hub_data_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="hub_ul_", dir=str(settings.hub_data_dir))
    os.close(fd)
    total_bytes = 0
    try:
        with open(tmp_path, "wb") as out:
            async for chunk in request.stream():
                if chunk:
                    out.write(chunk)
                    total_bytes += len(chunk)
        storage.upload_file(tmp_path, clean)
        if cache.is_cacheable(clean, size_bytes=total_bytes):
            cache.commit(Path(tmp_path), clean)
        meta.invalidate_path(clean)
        meta.set_size(clean, total_bytes)
        return {"ok": True, "path": clean, "public_url": public_url, "size_bytes": total_bytes}
    except Exception as exc:
        logger.exception("Storage upload failed for %s: %s", clean, exc)
        raise HTTPException(status_code=502, detail=f"Storage upload failed: {exc}") from exc
    finally:
        if os.path.isfile(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@router.delete("/api/storage/file/{remote_path:path}")
def storage_delete(
    remote_path: str,
    request: Request,
    recursive: bool = False,
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean = sanitize_remote_path(remote_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, clean, write=True)
    storage = _storage(request)
    deleted = storage.delete_recursive(clean) if recursive else storage.delete_file(clean)
    _cache(request).evict(clean, recursive=recursive)
    _meta_cache(request).invalidate_path(clean, recursive=recursive)
    return {"ok": True, "path": clean, "deleted": bool(deleted)}


@router.get("/api/storage/list/{remote_dir:path}")
def storage_list(
    remote_dir: str,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean = sanitize_remote_path(remote_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, f"{clean}/", write=False)
    meta = _meta_cache(request)
    cached_files = meta.get_files(clean)
    if cached_files is not None:
        return {"dir": clean, "files": cached_files}
    files = _storage(request).list_files(clean)
    meta.set_files(clean, files)
    return {"dir": clean, "files": files}


@router.get("/api/storage/list-entries")
@router.get("/api/storage/list-entries/{remote_dir:path}")
def storage_list_entries(
    request: Request,
    remote_dir: str = "",
    actor: AuthContext = Depends(get_current_actor_allow_job),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean = sanitize_remote_path(remote_dir) if remote_dir and remote_dir.strip("/") else ""
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_storage_access(actor, settings, f"{clean}/" if clean else "", write=False)
    meta = _meta_cache(request)
    cached_entries = meta.get_entries(clean)
    if cached_entries is not None:
        return {"dir": clean, "entries": cached_entries}
    entries = _storage(request).list_entries(clean)
    meta.set_entries(clean, entries)
    return {"dir": clean, "entries": entries}


@router.post("/api/storage/test-write")
def storage_test_write(
    request: Request,
    user: AuthContext = Depends(require_scope("storage:write")),
) -> dict[str, Any]:
    storage = _storage(request)
    probe_key = f"_probe/modelshub_write_test_{secrets.token_hex(4)}.txt"
    payload = f"ok:{time.time()}".encode()
    base_dir = getattr(storage, "base_dir", str(getattr(storage, "root", "")))
    t0 = time.monotonic()
    try:
        storage.upload_bytes(payload, probe_key)
        read_back = storage.download_bytes(probe_key)
        if read_back != payload:
            raise RuntimeError("Probe read-back content mismatch.")
        storage.delete_file(probe_key)
        return {
            "ok": True,
            "base_dir": base_dir,
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "root_entries": _safe_list_root_entries(storage),
        }
    except Exception as exc:
        logger.warning("Storage write probe failed: %s", exc)
        return {
            "ok": False,
            "base_dir": base_dir,
            "error": str(exc),
            "root_entries": _safe_list_root_entries(storage),
        }


@router.post("/api/storage/init-storage")
@router.post("/api/storage/init-aruba")
def storage_init_folders(
    request: Request,
    settings: HubSettings = Depends(get_settings),
    user: AuthContext = Depends(require_scope("admin")),
) -> dict[str, Any]:
    prefixes = [
        settings.storage_datasets_prefix,
        settings.storage_splits_prefix,
        settings.storage_feature_packs_prefix,
        settings.storage_runs_prefix,
        settings.storage_checkpoints_prefix,
    ]
    return init_project_folders(_storage(request), prefixes)


@router.delete("/api/cache")
def clear_cache(
    request: Request,
    user: AuthContext = Depends(require_scope("admin")),
) -> dict[str, Any]:
    _meta_cache(request).clear()
    return _cache(request).clear()


@router.get("/api/packs", response_model=list[PackResponse])
@router.get("/api/feature-packs", response_model=list[PackResponse])
def list_packs(
    kind: str | None = None,
    name: str | None = None,
    db: HubDatabase = Depends(get_db),
    user: AuthContext = Depends(get_current_user),
) -> list[PackResponse]:
    clauses: list[str] = []
    params: list[Any] = []
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if name:
        clauses.append("name = ?")
        params.append(name)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.fetch_all(
        f"SELECT * FROM feature_packs {where_sql} ORDER BY created_at DESC",
        tuple(params),
    )
    return [_serialize_pack(r) for r in rows]


@router.post("/api/packs", response_model=PackResponse)
@router.post("/api/feature-packs", response_model=PackResponse)
def register_pack(
    payload: PackRegisterRequest,
    db: HubDatabase = Depends(get_db),
    settings: HubSettings = Depends(get_settings),
    user: AuthContext = Depends(require_scope("storage:write")),
) -> PackResponse:
    clean_key = sanitize_remote_path(payload.remote_key)
    public_url = build_public_url(settings.effective_public_base_url, clean_key)
    pack_id = f"pk-{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    db.execute(
        """
        INSERT OR REPLACE INTO feature_packs (
            id, name, version, kind, sha256, split_hash, size_bytes,
            remote_key, public_url, metadata_json, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pack_id,
            payload.name,
            payload.version,
            payload.kind,
            payload.sha256,
            payload.split_hash,
            payload.size_bytes,
            clean_key,
            public_url,
            json.dumps(payload.metadata),
            user.user_id,
            now,
        ),
    )
    row = db.fetch_one(
        "SELECT * FROM feature_packs WHERE kind = ? AND name = ? AND version = ?",
        (payload.kind, payload.name, payload.version),
    )
    assert row is not None
    return _serialize_pack(row)


@router.get("/api/packs/{name}/{version}", response_model=PackResponse)
@router.get("/api/feature-packs/{name}/{version}", response_model=PackResponse)
def get_pack(
    name: str,
    version: str,
    kind: str = "feature_pack",
    db: HubDatabase = Depends(get_db),
    actor: AuthContext = Depends(get_current_actor_allow_job),
) -> PackResponse:
    if version == "latest":
        row = db.fetch_one(
            "SELECT * FROM feature_packs WHERE kind = ? AND name = ? ORDER BY created_at DESC LIMIT 1",
            (kind, name),
        )
    else:
        row = db.fetch_one(
            "SELECT * FROM feature_packs WHERE kind = ? AND name = ? AND version = ?",
            (kind, name, version),
        )
    if not row:
        raise HTTPException(status_code=404, detail=f"{kind} '{name}@{version}' not found.")
    return _serialize_pack(row)
