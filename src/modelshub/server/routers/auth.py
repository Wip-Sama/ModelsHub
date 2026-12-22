"""Authentik OIDC login/callback/logout, Device Flow, user preferences, and PAT management."""

from __future__ import annotations

import hmac
import html
import json
import logging
import secrets
import time
import urllib.parse
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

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
    CliLoginPollRequest,
    CliLoginStartRequest,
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
    post_login = request.cookies.get("modelshub_post_login", "")
    target_url = post_login if (post_login.startswith("/auth/cli") and "://" not in post_login) else "/"
    resp = RedirectResponse(url=target_url, status_code=302)
    resp.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        max_age=settings.session_ttl_seconds,
        path="/",
    )
    if post_login:
        resp.delete_cookie("modelshub_post_login", path="/")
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


def _cli_login_store(request: Request) -> dict[str, dict[str, Any]]:
    store: dict[str, dict[str, Any]] | None = getattr(request.app.state, "cli_login_requests", None)
    if store is None:
        store = {}
        request.app.state.cli_login_requests = store
    now = time.time()
    expired = [k for k, v in store.items() if float(v.get("expires_at", 0)) < now]
    for k in expired:
        store.pop(k, None)
    return store


def _resolve_browser_user(
    request: Request,
    settings: HubSettings,
    db: HubDatabase,
) -> dict[str, Any] | None:
    cookie_val = request.cookies.get(settings.session_cookie_name)
    if cookie_val:
        row = db.fetch_one(
            """
            SELECT u.* FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (hash_secret(cookie_val), time.time()),
        )
        if row:
            return row
    if settings.hub_allow_dev_auth and not settings.oidc_configured:
        return ensure_user_record(
            db,
            oidc_sub="dev-admin",
            email="dev@modelshub.local",
            display_name="Dev Admin",
            role="admin",
            oidc_groups=["modelshub-admins"],
        )
    return None


def _render_cli_page(title: str, body_html: str) -> HTMLResponse:
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>{html.escape(title)}</title>
  <style>
    body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:#0b1120; color:#e2e8f0;
            display:flex; align-items:center; justify-content:center; min-height:100vh; padding:24px; }}
    .card {{ background:#111827; border:1px solid #1f2937; border-radius:14px; padding:28px;
             max-width:440px; width:100%; box-shadow:0 20px 50px rgba(0,0,0,.45); }}
    h1 {{ margin:0 0 12px; font-size:20px; color:#f8fafc; }}
    p {{ margin:0 0 14px; color:#94a3b8; font-size:14px; line-height:1.5; }}
    .code {{ font-family:ui-monospace,monospace; font-size:22px; letter-spacing:2px; color:#38bdf8;
             background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:12px; text-align:center;
             margin:16px 0; }}
    button {{ width:100%; padding:12px 16px; border:0; border-radius:8px; font-weight:600; font-size:15px;
              background:#10b981; color:#042f2e; cursor:pointer; }}
    button:hover {{ background:#34d399; }}
    .ok {{ color:#34d399; font-weight:600; }}
    .err {{ color:#f87171; font-weight:600; }}
  </style>
</head>
<body><div class="card">{body_html}</div></body>
</html>"""
    return HTMLResponse(content=page)


@router.post("/api/auth/cli/start")
def cli_login_start(
    request: Request,
    payload: CliLoginStartRequest | None = None,
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    """Start a Hub Browser Handoff CLI login session (works with standard Web OIDC, no Device Flow needed)."""
    req_data = payload or CliLoginStartRequest()
    request_id = f"cli-{uuid.uuid4().hex[:16]}"
    poll_secret = secrets.token_urlsafe(24)
    raw_code = secrets.token_hex(4).upper()
    user_code = f"{raw_code[:4]}-{raw_code[4:]}"
    csrf_token = secrets.token_urlsafe(16)
    expires_in = 600
    _cli_login_store(request)[request_id] = {
        "request_id": request_id,
        "poll_secret": poll_secret,
        "user_code": user_code,
        "csrf_token": csrf_token,
        "token_name": req_data.token_name,
        "client_host": req_data.client_host,
        "status": "pending",
        "expires_at": time.time() + expires_in,
    }
    verification_uri = f"{settings.normalized_public_url}/auth/cli?code={urllib.parse.quote(user_code)}"
    return {
        "request_id": request_id,
        "poll_secret": poll_secret,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "interval": 2,
        "expires_in": expires_in,
    }


@router.get("/auth/cli")
def cli_login_page(
    request: Request,
    code: str = "",
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
):
    """Browser confirmation page for ``modelshub auth login``."""
    user_row = _resolve_browser_user(request, settings, db)
    if user_row is None:
        if settings.oidc_configured:
            target = f"/auth/cli?code={urllib.parse.quote(code)}"
            resp = RedirectResponse(url="/auth/login", status_code=302)
            resp.set_cookie(
                key="modelshub_post_login",
                value=target,
                httponly=True,
                secure=settings.secure_cookies,
                samesite="lax",
                max_age=600,
                path="/",
            )
            return resp
        return _render_cli_page(
            "ModelsHub CLI Login",
            '<h1>Sign-in Required</h1><p class="err">OIDC is not configured on this server.</p>',
        )

    store = _cli_login_store(request)
    match = next((v for v in store.values() if v.get("user_code") == code.strip().upper()), None)
    if not match or match.get("status") != "pending":
        return _render_cli_page(
            "ModelsHub CLI Login",
            '<h1>Invalid or Expired Code</h1>'
            '<p class="err">This CLI login code is invalid, expired, or already used. '
            'Run <code>modelshub auth login</code> again.</p>',
        )

    host_line = (
        f"<p>Device: <strong>{html.escape(str(match['client_host']))}</strong></p>"
        if match.get("client_host")
        else ""
    )
    body = (
        f"<h1>Authorize {html.escape(settings.hub_project_name)} CLI</h1>"
        f"<p>Signed in as <strong>{html.escape(str(user_row['display_name']))}</strong> "
        f"({html.escape(str(user_row['email']))})</p>"
        f"{host_line}"
        f'<div class="code">{html.escape(str(match["user_code"]))}</div>'
        f'<p>Confirm this code matches your terminal to mint a 90-day Personal Access Token '
        f'named <code>{html.escape(str(match["token_name"]))}</code>.</p>'
        f'<form method="post" action="/auth/cli/approve">'
        f'<input type="hidden" name="request_id" value="{html.escape(str(match["request_id"]))}" />'
        f'<input type="hidden" name="csrf_token" value="{html.escape(str(match["csrf_token"]))}" />'
        f'<button type="submit">Approve CLI Login</button>'
        f"</form>"
    )
    return _render_cli_page(f"Authorize {settings.hub_project_name} CLI", body)


@router.post("/auth/cli/approve")
def cli_login_approve(
    request: Request,
    request_id: str = Form(...),
    csrf_token: str = Form(...),
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
) -> HTMLResponse:
    """Approve a pending CLI login request and mint a Personal Access Token."""
    user_row = _resolve_browser_user(request, settings, db)
    if user_row is None:
        raise HTTPException(status_code=401, detail="Browser session required.")
    entry = _cli_login_store(request).get(request_id)
    if not entry or entry.get("status") != "pending":
        return _render_cli_page(
            "CLI Login Expired",
            '<h1>Request Expired</h1><p class="err">Please run <code>modelshub auth login</code> again.</p>',
        )
    if not hmac.compare_digest(str(entry.get("csrf_token") or ""), csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    role = str(user_row.get("role") or "member")
    scopes = (
        ["read", "jobs:write", "storage:write", "admin"]
        if role == "admin"
        else ["read", "jobs:write", "storage:write"]
    )
    pat = _mint_pat_row(
        db,
        user_id=str(user_row["id"]),
        name=str(entry.get("token_name") or "cli-login"),
        scopes=scopes,
        expires_days=90,
    )
    entry["status"] = "approved"
    entry["token"] = pat.token
    entry["token_prefix"] = pat.token_prefix
    entry["user"] = {
        "id": user_row["id"],
        "email": user_row["email"],
        "display_name": user_row["display_name"],
        "role": role,
    }
    return _render_cli_page(
        "CLI Authorized",
        '<h1>CLI Authorized</h1>'
        '<p class="ok">Your terminal is now authenticated!</p>'
        '<p>You can close this browser tab and return to your terminal.</p>',
    )


@router.post("/api/auth/cli/poll")
def cli_login_poll(
    request: Request,
    payload: CliLoginPollRequest,
) -> dict[str, Any]:
    """Poll for completion of a Hub Browser Handoff CLI login session."""
    store = _cli_login_store(request)
    entry = store.get(payload.request_id)
    if not entry:
        return {"status": "error", "detail": "CLI login request expired or not found."}
    if not hmac.compare_digest(str(entry.get("poll_secret") or ""), payload.poll_secret):
        raise HTTPException(status_code=403, detail="Invalid poll secret.")
    if entry.get("status") == "pending":
        return {"status": "pending"}
    if entry.get("status") == "approved":
        store.pop(payload.request_id, None)
        return {
            "status": "approved",
            "token": entry["token"],
            "token_prefix": entry["token_prefix"],
            "user": entry["user"],
        }
    return {"status": "error", "detail": "CLI login denied."}


@router.post("/api/auth/device/start")
def device_flow_start(request: Request) -> dict[str, Any]:
    oidc = _get_oidc_client(request)
    try:
        return oidc.start_device_flow()
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/auth/device/poll")
def device_flow_poll(
    request: Request,
    payload: DeviceFlowPollRequest,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    oidc = _get_oidc_client(request)
    try:
        status, data = oidc.poll_device_flow(payload.device_code)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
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
