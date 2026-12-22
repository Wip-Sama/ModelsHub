"""Job submission, sweeps, bootstrap redemption, heartbeats, SSE logs, leaderboard & eval routes."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from modelshub.server.auth.deps import (
    AuthContext,
    get_current_actor_allow_job,
    get_current_user,
    require_scope,
)
from modelshub.server.compute.manager import JobManager
from modelshub.server.schemas import (
    BootstrapRedeemRequest,
    JobArtifactRegisterRequest,
    JobHeartbeatRequest,
    JobLogsAppendRequest,
    JobPruneRequest,
    JobSubmitRequest,
    SweepSubmitRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["jobs"])


def _manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _assert_job_token_matches(actor: AuthContext, job_id: str) -> None:
    if actor.is_job_token:
        if actor.job_id != job_id:
            raise HTTPException(
                status_code=403,
                detail=f"Job token for '{actor.job_id}' cannot access job '{job_id}'.",
            )
    elif not actor.has_scope("jobs:write"):
        raise HTTPException(status_code=403, detail="Missing required scope: jobs:write")


@router.post("/api/jobs/submit")
def submit_job(
    payload: JobSubmitRequest,
    request: Request,
    user: AuthContext = Depends(require_scope("jobs:write")),
) -> dict[str, Any]:
    return _manager(request).submit(
        user_id=user.user_id,
        req=payload,
        async_exec=True,
        user_preferences=user.preferences,
    )


@router.post("/api/jobs/sweep")
def submit_sweep(
    payload: SweepSubmitRequest,
    request: Request,
    user: AuthContext = Depends(require_scope("jobs:write")),
) -> dict[str, Any]:
    mgr = _manager(request)
    created: list[dict[str, Any]] = []
    for extra_overrides in payload.grid:
        req = payload.base.model_copy(
            update={"overrides": [*payload.base.overrides, *extra_overrides]}
        )
        created.append(
            mgr.submit(
                user_id=user.user_id,
                req=req,
                async_exec=True,
                user_preferences=user.preferences,
            )
        )
    return {"ok": True, "count": len(created), "jobs": created}


@router.post("/api/jobs/redeem-bootstrap")
def redeem_bootstrap(
    payload: BootstrapRedeemRequest,
    request: Request,
) -> dict[str, Any]:
    entry = _manager(request).redeem_bootstrap_ticket(payload.ticket)
    if not entry:
        raise HTTPException(
            status_code=401,
            detail="Invalid, expired, or already-used bootstrap ticket.",
        )
    return entry


@router.get("/api/jobs")
def list_jobs(
    request: Request,
    backend: str | None = None,
    status: str | None = None,
    model_family: str | None = None,
    mine: bool = False,
    limit: int = 50,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    total, jobs = _manager(request).list_jobs(
        backend=backend,
        status=status,
        model_family=model_family,
        created_by=user.user_id if mine else None,
        limit=limit,
    )
    return {"total": total, "jobs": jobs}


@router.post("/api/jobs/prune")
def prune_jobs(
    payload: JobPruneRequest,
    request: Request,
    user: AuthContext = Depends(require_scope("admin")),
) -> dict[str, Any]:
    return _manager(request).prune_jobs(
        statuses=payload.statuses,
        backend=payload.backend,
        delete_all=payload.all,
        keep_latest=payload.keep_latest,
    )


@router.get("/api/leaderboard")
def get_leaderboard(
    request: Request,
    limit: int = 100,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    entries = _manager(request).leaderboard(limit=limit)
    return {"count": len(entries), "entries": entries}


@router.get("/api/jobs/{job_id}")
def get_job(
    job_id: str,
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    job = _manager(request).get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/api/jobs/{job_id}/stop")
def stop_job(
    job_id: str,
    request: Request,
    user: AuthContext = Depends(require_scope("jobs:write")),
) -> dict[str, Any]:
    mgr = _manager(request)
    row = mgr.get_job_row(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    if row["created_by"] != user.user_id and user.role != "admin":
        raise HTTPException(
            status_code=403, detail="Only the job owner or an admin can stop this run."
        )
    return mgr.stop_job(job_id, requested_by=user.display_name or user.email)


@router.post("/api/jobs/{job_id}/heartbeat")
def job_heartbeat(
    job_id: str,
    payload: JobHeartbeatRequest,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
) -> dict[str, Any]:
    _assert_job_token_matches(actor, job_id)
    try:
        return _manager(request).record_heartbeat(job_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/jobs/{job_id}/logs")
def append_job_logs(
    job_id: str,
    payload: JobLogsAppendRequest,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
) -> dict[str, Any]:
    _assert_job_token_matches(actor, job_id)
    mgr = _manager(request)
    if not mgr.get_job_row(job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    mgr.append_logs(job_id, payload.content)
    return {"ok": True}


@router.get("/api/jobs/{job_id}/logs")
def get_job_logs(
    job_id: str,
    request: Request,
    tail: int = 200,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    return {"job_id": job_id, "logs": _manager(request).read_logs(job_id, tail_lines=tail)}


@router.get("/api/jobs/{job_id}/logs/stream")
async def stream_job_logs(
    job_id: str,
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> StreamingResponse:
    """Server-Sent Events (SSE) stream of redacted job logs."""
    mgr = _manager(request)

    async def _events() -> AsyncIterator[str]:
        byte_offset = 0
        for _ in range(300):
            if await request.is_disconnected():
                break
            delta, byte_offset = mgr.read_logs_from_offset(job_id, byte_offset)
            if delta:
                for line in delta.splitlines():
                    yield f"data: {json.dumps({'line': line})}\n\n"
            job = mgr.get_job(job_id)
            if job and job["status"] in ("completed", "failed", "cancelled", "timed_out"):
                # Flush any final bytes written just before terminal status
                tail_delta, byte_offset = mgr.read_logs_from_offset(job_id, byte_offset)
                if tail_delta:
                    for line in tail_delta.splitlines():
                        yield f"data: {json.dumps({'line': line})}\n\n"
                yield f"event: end\ndata: {json.dumps({'status': job['status']})}\n\n"
                break
            await asyncio.sleep(1.5)

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/jobs/{job_id}/artifacts")
def register_job_artifact(
    job_id: str,
    payload: JobArtifactRegisterRequest,
    request: Request,
    actor: AuthContext = Depends(get_current_actor_allow_job),
) -> dict[str, Any]:
    _assert_job_token_matches(actor, job_id)
    return _manager(request).register_artifact(
        job_id=job_id,
        kind=payload.kind,
        remote_key=payload.remote_key,
        size_bytes=payload.size_bytes,
        sha256=payload.sha256,
    )


@router.get("/api/jobs/{job_id}/eval")
def get_job_eval_predictions(
    job_id: str,
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    data = _manager(request).load_eval_predictions(job_id)
    if data is None:
        raise HTTPException(status_code=404, detail="eval_predictions.json not found for this job.")
    return data
