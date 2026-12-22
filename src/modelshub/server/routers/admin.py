"""Admin-only management routes: team users, roles, sessions, PAT audit, and system overview."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from modelshub import __version__
from modelshub.server.auth.deps import (
    AuthContext,
    get_db,
    get_settings,
    require_scope,
)
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase, utc_now_iso
from modelshub.server.maintenance import run_maintenance_cycle
from modelshub.server.notifications.telegram import TelegramNotifier
from modelshub.server.schemas import TelegramTestRequest
from modelshub.storage.backends import StorageBackend
from modelshub.storage.cache import ArchiveCache

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["admin"])


class RoleUpdateRequest(BaseModel):
    role: Literal["admin", "member"]


@router.get("/overview")
def admin_overview(
    request: Request,
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    users_rows = db.fetch_all("SELECT * FROM users ORDER BY created_at ASC")
    cred_rows = db.fetch_all(
        "SELECT user_id, provider, verification_status, last_verified_at FROM user_credentials"
    )
    tok_rows = db.fetch_all("SELECT user_id, revoked_at, expires_at FROM api_tokens")
    job_counts = db.fetch_all(
        "SELECT created_by, status, COUNT(*) AS cnt FROM jobs GROUP BY created_by, status"
    )

    creds_by_user: dict[str, dict[str, str]] = {}
    for row in cred_rows:
        creds_by_user.setdefault(row["user_id"], {})[row["provider"]] = row["verification_status"]

    now_ts = time.time()
    active_pats_by_user: dict[str, int] = {}
    for row in tok_rows:
        if row["revoked_at"]:
            continue
        if row["expires_at"] is not None and float(row["expires_at"]) < now_ts:
            continue
        active_pats_by_user[row["user_id"]] = active_pats_by_user.get(row["user_id"], 0) + 1

    jobs_by_user: dict[str, int] = {}
    status_totals: dict[str, int] = {}
    for row in job_counts:
        cnt = int(row["cnt"])
        jobs_by_user[row["created_by"]] = jobs_by_user.get(row["created_by"], 0) + cnt
        st = str(row["status"])
        status_totals[st] = status_totals.get(st, 0) + cnt

    team: list[dict[str, Any]] = []
    for u in users_rows:
        uid = u["id"]
        c_map = creds_by_user.get(uid, {})
        oidc_groups: list[str] = []
        try:
            parsed_groups = json.loads(u.get("oidc_groups_json") or "[]")
            if isinstance(parsed_groups, list):
                oidc_groups = [str(g) for g in parsed_groups]
        except json.JSONDecodeError:
            oidc_groups = []
        team.append(
            {
                "id": uid,
                "email": u["email"],
                "display_name": u["display_name"],
                "role": u["role"],
                "oidc_groups": oidc_groups,
                "created_at": u["created_at"],
                "last_login_at": u["last_login_at"],
                "active_pats": active_pats_by_user.get(uid, 0),
                "total_jobs": jobs_by_user.get(uid, 0),
                "credentials": {
                    "kaggle": c_map.get("kaggle"),
                    "colab": c_map.get("colab"),
                    "mlflow": c_map.get("mlflow"),
                    "github": c_map.get("github"),
                },
            }
        )

    active_sessions_row = db.fetch_one(
        "SELECT COUNT(*) AS cnt FROM sessions WHERE expires_at >= ?", (now_ts,)
    )
    packs_row = db.fetch_one("SELECT COUNT(*) AS cnt FROM feature_packs")

    storage: StorageBackend = request.app.state.storage
    cache: ArchiveCache = request.app.state.archive_cache

    return {
        "timestamp_utc": utc_now_iso(),
        "system": {
            "service": "modelshub",
            "project_name": settings.hub_project_name,
            "version": __version__,
            "public_url": settings.normalized_public_url,
            "oidc_configured": settings.oidc_configured,
            "oidc_issuer_url": settings.oidc_issuer_url,
            "dev_auth_enabled": settings.hub_allow_dev_auth and not settings.oidc_configured,
            "service_token_configured": bool(settings.hub_service_token.strip()),
            "mlflow_tracking_uri": settings.mlflow_tracking_uri,
            "repo_url": settings.repo_url,
            "github_token_configured": bool(settings.github_token.strip()),
            "telegram_configured": settings.telegram_configured,
            "telegram_default_chat_configured": bool(settings.telegram_default_chat_id.strip()),
            "discord_configured": bool(settings.discord_webhook_url.strip()),
            "webhook_configured": bool(settings.webhook_url.strip()),
            "log_retention_days": settings.hub_log_retention_days,
            "active_sessions": int(active_sessions_row["cnt"]) if active_sessions_row else 0,
            "feature_packs_count": int(packs_row["cnt"]) if packs_row else 0,
            "job_counts": {
                "total": sum(status_totals.values()),
                "running": status_totals.get("running", 0)
                + status_totals.get("submitted_to_kaggle", 0),
                "completed": status_totals.get("completed", 0),
                "failed": status_totals.get("failed", 0),
            },
        },
        "storage": {
            "backend": type(storage).__name__,
            "base_dir": getattr(storage, "base_dir", str(getattr(storage, "root", ""))),
            "public_base_url": settings.effective_public_base_url,
            "prefixes": {
                "datasets": settings.storage_datasets_prefix,
                "splits": settings.storage_splits_prefix,
                "feature_packs": settings.storage_feature_packs_prefix,
                "runs": settings.storage_runs_prefix,
                "checkpoints": settings.storage_checkpoints_prefix,
            },
            **cache.status(),
        },
        "users": team,
    }


@router.patch("/users/{user_id}/role")
def update_user_role(
    user_id: str,
    payload: RoleUpdateRequest,
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    if user_id == admin.user_id and payload.role != "admin":
        raise HTTPException(status_code=400, detail="Cannot demote your own admin account.")
    changed = db.execute("UPDATE users SET role = ? WHERE id = ?", (payload.role, user_id))
    if changed == 0:
        raise HTTPException(status_code=404, detail="User not found.")
    logger.info("Admin %s updated role of %s to %s", admin.email, user_id, payload.role)
    return {"ok": True, "user_id": user_id, "role": payload.role}


@router.delete("/users/{user_id}/sessions")
def revoke_user_sessions(
    user_id: str,
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    removed = db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    logger.info("Admin %s revoked %d session(s) for %s", admin.email, removed, user_id)
    return {"ok": True, "user_id": user_id, "revoked_sessions": removed}


@router.get("/tokens")
def list_all_tokens(
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.fetch_all(
        """
        SELECT t.id, t.user_id, u.display_name, u.email, t.name, t.token_prefix,
               t.scopes_json, t.expires_at, t.revoked_at, t.last_used_at, t.created_at
        FROM api_tokens t
        JOIN users u ON u.id = t.user_id
        ORDER BY t.created_at DESC
        """
    )
    return [
        {
            "id": r["id"],
            "user_id": r["user_id"],
            "owner_name": r["display_name"],
            "owner_email": r["email"],
            "name": r["name"],
            "token_prefix": r["token_prefix"],
            "scopes": json.loads(r["scopes_json"] or "[]"),
            "expires_at": r["expires_at"],
            "revoked_at": r["revoked_at"],
            "last_used_at": r["last_used_at"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@router.delete("/tokens/{token_id}")
def admin_revoke_token(
    token_id: str,
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    changed = db.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (utc_now_iso(), token_id),
    )
    if changed == 0:
        raise HTTPException(status_code=404, detail="Token not found or already revoked.")
    logger.info("Admin %s revoked token %s", admin.email, token_id)
    return {"ok": True, "token_id": token_id}


@router.post("/telegram/test")
def admin_telegram_test(
    request: Request,
    payload: TelegramTestRequest | None = None,
    admin: AuthContext = Depends(require_scope("admin")),
) -> dict[str, Any]:
    notifier: TelegramNotifier = request.app.state.telegram
    explicit = (payload.chat_id or "").strip() if payload else ""
    target = explicit or notifier.default_chat_id
    text = (
        f"🔔 <b>{notifier.project_name} — Admin Telegram Test</b>\n"
        f"Triggered by: <b>{admin.display_name}</b>\n"
        "Default hub bot notification channel is active."
    )
    res = notifier.send_message(target, text)
    if res.get("ok"):
        return {"ok": True, "chat_id": target, "detail": f"Test message delivered to chat {target}."}
    return {"ok": False, "chat_id": target, "detail": str(res.get("error") or "Send failed.")}


@router.post("/maintenance/run")
def admin_run_maintenance(
    request: Request,
    admin: AuthContext = Depends(require_scope("admin")),
    db: HubDatabase = Depends(get_db),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    """Trigger an immediate maintenance cycle (sessions, tickets, LRU cache, log retention)."""
    return run_maintenance_cycle(
        db=db,
        archive_cache=request.app.state.archive_cache,
        logs_dir=settings.hub_data_dir / "logs",
        log_retention_days=settings.hub_log_retention_days,
    )
