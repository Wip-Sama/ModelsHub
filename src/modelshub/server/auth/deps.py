"""FastAPI authentication and authorization dependencies (PAT, Service Token, Job JWT, Cookie, Dev)."""

from __future__ import annotations

import hmac
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import Depends, Header, HTTPException, Request

from modelshub.server.auth.tokens import PAT_PREFIX, hash_secret, verify_job_token
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase, utc_now_iso

ALL_SCOPES = ["read", "jobs:write", "storage:write", "admin"]
SERVICE_SCOPES = ["read", "storage:write"]


@dataclass
class AuthContext:
    """Represents the authenticated caller (session, PAT, service token, dev preview, or job JWT)."""

    user_id: str
    email: str
    display_name: str
    role: str
    preferences: dict[str, Any]
    auth_method: str  # "session", "pat", "service", "dev", "job"
    scopes: list[str]
    oidc_groups: list[str] | None = None
    token_id: str | None = None
    job_id: str | None = None

    @property
    def is_job_token(self) -> bool:
        return self.auth_method == "job" and self.job_id is not None

    @property
    def is_service_token(self) -> bool:
        return self.auth_method == "service"

    def has_scope(self, scope: str) -> bool:
        return "admin" in self.scopes or self.role == "admin" or scope in self.scopes


def ensure_user_record(
    db: HubDatabase,
    *,
    oidc_sub: str,
    email: str,
    display_name: str,
    role: str,
    oidc_groups: list[str] | None = None,
) -> dict[str, Any]:
    """Upsert an OIDC or dev user in SQLite and return the user row."""
    now = utc_now_iso()
    existing = db.fetch_one("SELECT * FROM users WHERE oidc_sub = ?", (oidc_sub,))
    if existing:
        if oidc_groups is not None:
            db.execute(
                """
                UPDATE users
                SET email = ?, display_name = ?, role = ?, oidc_groups_json = ?, last_login_at = ?
                WHERE id = ?
                """,
                (email, display_name, role, json.dumps(oidc_groups), now, existing["id"]),
            )
        else:
            db.execute(
                "UPDATE users SET email = ?, display_name = ?, role = ?, last_login_at = ? WHERE id = ?",
                (email, display_name, role, now, existing["id"]),
            )
        updated = db.fetch_one("SELECT * FROM users WHERE id = ?", (existing["id"],))
        assert updated is not None
        return updated

    user_id = f"usr-{uuid.uuid4().hex[:12]}"
    db.execute(
        """
        INSERT INTO users (id, oidc_sub, email, display_name, role, oidc_groups_json, preferences_json, created_at, last_login_at)
        VALUES (?, ?, ?, ?, ?, ?, '{}', ?, ?)
        """,
        (user_id, oidc_sub, email, display_name, role, json.dumps(oidc_groups or []), now, now),
    )
    created = db.fetch_one("SELECT * FROM users WHERE id = ?", (user_id,))
    assert created is not None
    return created


def _context_from_user_row(
    row: dict[str, Any],
    *,
    auth_method: str,
    scopes: list[str],
    token_id: str | None = None,
) -> AuthContext:
    prefs: dict[str, Any] = {}
    try:
        parsed = json.loads(row.get("preferences_json") or "{}")
        if isinstance(parsed, dict):
            prefs = parsed
    except json.JSONDecodeError:
        prefs = {}
    oidc_groups: list[str] = []
    try:
        parsed_groups = json.loads(row.get("oidc_groups_json") or "[]")
        if isinstance(parsed_groups, list):
            oidc_groups = [str(g) for g in parsed_groups]
    except json.JSONDecodeError:
        oidc_groups = []
    return AuthContext(
        user_id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        preferences=prefs,
        auth_method=auth_method,
        scopes=scopes,
        oidc_groups=oidc_groups,
        token_id=token_id,
    )


def get_settings(request: Request) -> HubSettings:
    return request.app.state.settings


def get_db(request: Request) -> HubDatabase:
    return request.app.state.db


def _extract_bearer(authorization: str | None) -> str | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization[len("Bearer ") :].strip()
    return token or None


def resolve_auth_context(
    request: Request,
    authorization: str | None = Header(default=None),
    allow_job_token: bool = False,
) -> AuthContext:
    """Resolve caller identity: PAT -> Service Token -> Job JWT -> Session Cookie -> Dev Preview."""
    settings: HubSettings = request.app.state.settings
    db: HubDatabase = request.app.state.db
    bearer = _extract_bearer(authorization)

    # 1. Bearer PAT
    if bearer and bearer.startswith(PAT_PREFIX):
        t_hash = hash_secret(bearer)
        row = db.fetch_one(
            """
            SELECT t.id AS tid, t.scopes_json, t.expires_at, t.revoked_at, u.*
            FROM api_tokens t
            JOIN users u ON u.id = t.user_id
            WHERE t.token_hash = ?
            """,
            (t_hash,),
        )
        if not row:
            raise HTTPException(status_code=403, detail="Invalid API token.")
        if row["revoked_at"]:
            raise HTTPException(status_code=403, detail="API token has been revoked.")
        if row["expires_at"] is not None and float(row["expires_at"]) < time.time():
            raise HTTPException(status_code=403, detail="API token has expired.")
        db.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (utc_now_iso(), row["tid"]))
        scopes = json.loads(row["scopes_json"] or '["read"]')
        return _context_from_user_row(row, auth_method="pat", scopes=scopes, token_id=row["tid"])

    # 2. Internal Service Token (scoped strictly to storage read/write — e.g. MLflow -> Hub)
    service_token = settings.hub_service_token.strip()
    if bearer and service_token and hmac.compare_digest(bearer, service_token):
        return AuthContext(
            user_id="service-internal",
            email="service@modelshub.internal",
            display_name="Internal Service",
            role="service",
            preferences={},
            auth_method="service",
            scopes=list(SERVICE_SCOPES),
        )

    # 3. Ephemeral Job JWT (only allowed on designated runner endpoints)
    if bearer:
        if not allow_job_token:
            raise HTTPException(
                status_code=403, detail="Job tokens are not permitted on this endpoint."
            )
        try:
            claims = verify_job_token(bearer, request.app.state.jwt_secret)
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=403, detail=f"Invalid or expired job token: {exc}") from exc
        return AuthContext(
            user_id=str(claims["sub"]),
            email=f"job:{claims['job_id']}",
            display_name=f"Job {claims['job_id']}",
            role="job",
            preferences={},
            auth_method="job",
            scopes=[],
            job_id=str(claims["job_id"]),
        )

    # 4. HttpOnly session cookie
    cookie_value = request.cookies.get(settings.session_cookie_name)
    if cookie_value:
        s_hash = hash_secret(cookie_value)
        row = db.fetch_one(
            """
            SELECT s.expires_at, u.*
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (s_hash,),
        )
        if row and float(row["expires_at"]) >= time.time():
            scopes = ALL_SCOPES if row["role"] == "admin" else ["read", "jobs:write", "storage:write"]
            return _context_from_user_row(row, auth_method="session", scopes=scopes)

    # 5. Explicit dev-mode preview (only when OIDC is NOT configured)
    if settings.hub_allow_dev_auth and not settings.oidc_configured:
        user_row = ensure_user_record(
            db,
            oidc_sub="dev-admin",
            email="dev@modelshub.local",
            display_name="Dev Admin",
            role="admin",
        )
        return _context_from_user_row(user_row, auth_method="dev", scopes=ALL_SCOPES)

    raise HTTPException(status_code=401, detail="Authentication required.")


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> AuthContext:
    """Require an authenticated user (Session, PAT, Service Token, or Dev Preview). Rejects Job JWTs."""
    return resolve_auth_context(request, authorization=authorization, allow_job_token=False)


def get_current_actor_allow_job(
    request: Request,
    authorization: str | None = Header(default=None),
) -> AuthContext:
    """Allow an authenticated user, service token, or job-scoped JWT."""
    return resolve_auth_context(request, authorization=authorization, allow_job_token=True)


def require_scope(scope: str):
    """Build a FastAPI dependency requiring the caller to hold a given scope."""

    def _checker(user: AuthContext = Depends(get_current_user)) -> AuthContext:
        if not user.has_scope(scope):
            raise HTTPException(status_code=403, detail=f"Missing required scope: {scope}")
        return user

    return _checker
