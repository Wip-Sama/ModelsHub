"""Personal Access Token (PAT), session, bootstrap ticket, and job-scoped JWT utilities."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

import jwt

PAT_PREFIX = "mhub_pat_"
JOB_TOKEN_ALGO = "HS256"


def hash_secret(raw_value: str) -> str:
    """Compute a SHA-256 hex digest for storing session, ticket, or PAT hashes."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def generate_pat() -> tuple[str, str, str]:
    """Generate a new Personal Access Token: ``(plaintext, display_prefix, sha256_hash)``."""
    short_id = secrets.token_hex(4)
    secret_part = secrets.token_urlsafe(32)
    full_token = f"{PAT_PREFIX}{short_id}_{secret_part}"
    display_prefix = f"{PAT_PREFIX}{short_id}"
    return full_token, display_prefix, hash_secret(full_token)


def generate_session_token() -> tuple[str, str]:
    """Generate a random opaque session token and its SHA-256 hash."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_secret(raw)


def generate_bootstrap_ticket() -> tuple[str, str]:
    """Generate a single-use bootstrap ticket and its SHA-256 hash."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_secret(raw)


def compare_digests(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


def mint_job_token(
    *,
    jwt_secret: str,
    job_id: str,
    user_id: str,
    ttl_seconds: int,
) -> str:
    """Mint a short-lived HS256 JWT strictly scoped to a single job ID."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": user_id,
        "job_id": job_id,
        "token_type": "job",
        "iat": now,
        "exp": now + max(300, int(ttl_seconds)),
    }
    return jwt.encode(payload, jwt_secret, algorithm=JOB_TOKEN_ALGO)


def verify_job_token(token: str, jwt_secret: str) -> dict[str, Any]:
    """Validate an ephemeral job-scoped JWT and return its decoded claims."""
    claims = jwt.decode(token, jwt_secret, algorithms=[JOB_TOKEN_ALGO])
    if claims.get("token_type") != "job" or not claims.get("job_id"):
        raise jwt.InvalidTokenError("Token is not a valid job-scoped token.")
    return claims
