"""Authentik OIDC login/callback/logout, Device Flow, user preferences, and PAT management."""

from __future__ import annotations

import json
import logging
import secrets
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from modelshub.server.auth.deps import (
    AuthContext,
    ensure_user_record,
    get_current_user,
    get_db,
    get_settings,
)
from modelshub.server.auth.oidc import (
    AuthentikOIDCClient,
    generate_pkce_pair,
    resolve_user_role,
)
from modelshub.server.auth.tokens import (
    generate_pat,
    generate_session_token,
    hash_secret,
)
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase, utc_now_iso
from modelshub.server.schemas import (
    DeviceFlowPollRequest,
    TokenCreateRequest,
    TokenCreateResponse,
    TokenInfoResponse,
    UserPreferencesUpdate,
    UserResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])


def _get_oidc_client(request: Request) -> AuthentikOIDCClient:
    client: AuthentikOIDCClient | None = getattr(request.app.state, "oidc_client", None)
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="OIDC is not configured on this server (set OIDC_ISSUER_URL and OIDC_CLIENT_ID).",
        )
    return client


def _pkce_store(request: Request) -> dict[str, dict[str, Any]]:
    store: dict[str, dict[str, Any]] = request.app.state.pkce_states
    now = time.time()
    expired = [k for k, v in store.items() if float(v.get("expires_at", 0)) < now]
    for k in expired:
        store.pop(k, None)
    return store


def _create_session(db: HubDatabase, settings: HubSettings, user_id: str) -> str:
    raw, s_hash = generate_session_token()
    session_id = f"ses-{uuid.uuid4().hex[:12]}"
    expires_at = time.time() + settings.session_ttl_seconds
    db.execute(
        "INSERT INTO sessions (id, user_id, token_hash, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
        (session_id, user_id, s_hash, expires_at, utc_now_iso()),
    )
    return raw


def _mint_pat_row(
    db: HubDatabase,
    *,
    user_id: str,
    name: str,
    scopes: list[str],
    expires_days: int | None,
) -> TokenCreateResponse:
    token_id = f"tok-{uuid.uuid4().hex[:12]}"
    plaintext, prefix, t_hash = generate_pat()
    expires_at = time.time() + expires_days * 86400.0 if expires_days else None
    now = utc_now_iso()
    db.execute(
        """
        INSERT INTO api_tokens (id, user_id, name, token_prefix, token_hash, scopes_json, expires_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (token_id, user_id, name, prefix, t_hash, json.dumps(scopes), expires_at, now),
    )
    return TokenCreateResponse(
        id=token_id,
        name=name,
        token_prefix=prefix,
        token=plaintext,
        scopes=scopes,
        expires_at=expires_at,
        created_at=now,
    )


@router.get("/auth/login")
def oidc_login(
    request: Request,
    settings: HubSettings = Depends(get_settings),
) -> RedirectResponse:
    """Start OIDC Authorization Code Flow with PKCE."""
    oidc = _get_oidc_client(request)
    state = secrets.token_urlsafe(24)
    verifier, challenge = generate_pkce_pair()
    redirect_uri = f"{settings.normalized_public_url}/auth/callback"
    _pkce_store(request)[state] = {
        "verifier": verifier,
        "redirect_uri": redirect_uri,
        "expires_at": time.time() + 600.0,
    }
    auth_url = oidc.build_authorization_url(
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=challenge,
    )
    return RedirectResponse(url=auth_url, status_code=302)


@router.get("/auth/callback")
def oidc_callback(
    request: Request,
    code: str,
    state: str,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
) -> RedirectResponse:
    """Complete OIDC login, verify group allowlist, and set HttpOnly session cookie."""
    oidc = _get_oidc_client(request)
    entry = _pkce_store(request).pop(state, None)
    if not entry:
        raise HTTPException(status_code=400, detail="Invalid or expired OIDC state.")

    token_data = oidc.exchange_code(
        code=code,
        redirect_uri=entry["redirect_uri"],
        code_verifier=entry["verifier"],
    )
    access_token = str(token_data.get("access_token") or "")
    if not access_token:
        raise HTTPException(status_code=401, detail="OIDC token response missing access_token.")

    id_token = str(token_data.get("id_token") or "")
    try:
        identity = oidc.fetch_identity(access_token, id_token=id_token)
    except TypeError:
        identity = oidc.fetch_identity(access_token)
    try:
        role = resolve_user_role(
            identity.groups,
            settings.allowed_groups_list,
            settings.admin_groups_list,
            require_role=settings.oidc_require_role,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    user_row = ensure_user_record(
        db,
        oidc_sub=identity.sub,
        email=identity.email,
        display_name=identity.display_name,
        role=role,
        oidc_groups=identity.groups,
    )
    session_token = _create_session(db, settings, user_row["id"])
    resp = RedirectResponse(url="/", status_code=302)
    resp.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        max_age=settings.session_ttl_seconds,
        path="/",
    )
    return resp


@router.post("/auth/logout")
def oidc_logout(
    request: Request,
    response: Response,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    cookie_value = request.cookies.get(settings.session_cookie_name)
    if cookie_value:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_secret(cookie_value),))
    response.delete_cookie(settings.session_cookie_name, path="/")
    return {"ok": True}


@router.get("/api/auth/config")
def auth_public_config(settings: HubSettings = Depends(get_settings)) -> dict[str, Any]:
    """Return non-sensitive auth capabilities and project branding for the Web UI."""
    return {
        "project_name": settings.hub_project_name,
        "default_entrypoint": settings.default_entrypoint,
        "default_branch": settings.default_branch,
        "leaderboard_metrics": settings.leaderboard_metrics_list,
        "oidc_configured": settings.oidc_configured,
        "dev_auth_enabled": settings.hub_allow_dev_auth and not settings.oidc_configured,
        "mlflow_tracking_uri": settings.mlflow_tracking_uri,
        "storage_public_base_url": settings.effective_public_base_url,
    }


@router.post("/api/auth/device/start")
def device_flow_start(request: Request) -> dict[str, Any]:
    oidc = _get_oidc_client(request)
    return oidc.start_device_flow()


@router.post("/api/auth/device/poll")
def device_flow_poll(
    request: Request,
    payload: DeviceFlowPollRequest,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    oidc = _get_oidc_client(request)
    status, data = oidc.poll_device_flow(payload.device_code)
    if status in ("pending", "slow_down"):
        return {"status": status}
    if status != "approved":
        return {"status": "error", "detail": data.get("error_description") or data.get("error") or "denied"}

    access_token = str(data.get("access_token") or "")
    id_token = str(data.get("id_token") or "")
    try:
        identity = oidc.fetch_identity(access_token, id_token=id_token)
    except TypeError:
        identity = oidc.fetch_identity(access_token)
    try:
        role = resolve_user_role(
            identity.groups,
            settings.allowed_groups_list,
            settings.admin_groups_list,
            require_role=settings.oidc_require_role,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    user_row = ensure_user_record(
        db,
        oidc_sub=identity.sub,
        email=identity.email,
        display_name=identity.display_name,
        role=role,
        oidc_groups=identity.groups,
    )
    scopes = (
        ["read", "jobs:write", "storage:write", "admin"]
        if role == "admin"
        else ["read", "jobs:write", "storage:write"]
    )
    pat = _mint_pat_row(
        db,
        user_id=user_row["id"],
        name=payload.token_name,
        scopes=scopes,
        expires_days=90,
    )
    return {
        "status": "approved",
        "token": pat.token,
        "token_prefix": pat.token_prefix,
        "user": {
            "id": user_row["id"],
            "email": user_row["email"],
            "display_name": user_row["display_name"],
            "role": role,
        },
    }


@router.get("/api/me", response_model=UserResponse)
def get_me(user: AuthContext = Depends(get_current_user)) -> UserResponse:
    return UserResponse(
        id=user.user_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        oidc_groups=user.oidc_groups or [],
        preferences=user.preferences,
        auth_method=user.auth_method,
        scopes=user.scopes,
    )


@router.patch("/api/me/preferences")
def update_preferences(
    payload: UserPreferencesUpdate,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    prefs = dict(user.preferences)
    for k, v in payload.model_dump(exclude_none=True).items():
        prefs[k] = v
    db.execute(
        "UPDATE users SET preferences_json = ? WHERE id = ?",
        (json.dumps(prefs), user.user_id),
    )
    return {"ok": True, "preferences": prefs}


@router.get("/api/tokens", response_model=list[TokenInfoResponse])
def list_tokens(
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> list[TokenInfoResponse]:
    rows = db.fetch_all(
        "SELECT * FROM api_tokens WHERE user_id = ? ORDER BY created_at DESC",
        (user.user_id,),
    )
    return [
        TokenInfoResponse(
            id=r["id"],
            name=r["name"],
            token_prefix=r["token_prefix"],
            scopes=json.loads(r["scopes_json"] or "[]"),
            expires_at=r["expires_at"],
            revoked_at=r["revoked_at"],
            last_used_at=r["last_used_at"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


@router.post("/api/tokens", response_model=TokenCreateResponse)
def create_token(
    payload: TokenCreateRequest,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> TokenCreateResponse:
    requested_scopes = list(payload.scopes)
    if "admin" in requested_scopes and user.role != "admin":
        raise HTTPException(
            status_code=403, detail="Only admins can mint tokens with 'admin' scope."
        )
    return _mint_pat_row(
        db,
        user_id=user.user_id,
        name=payload.name,
        scopes=requested_scopes,
        expires_days=payload.expires_days,
    )


@router.delete("/api/tokens/{token_id}")
def revoke_token(
    token_id: str,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    changed = db.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
        (utc_now_iso(), token_id, user.user_id),
    )
    if changed == 0:
        raise HTTPException(status_code=404, detail="Token not found or already revoked.")
    return {"ok": True, "token_id": token_id}
