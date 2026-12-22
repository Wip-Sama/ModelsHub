"""Authentik OIDC client supporting Authorization Code + PKCE, role/group checks & Device Flow."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def generate_pkce_pair() -> tuple[str, str]:
    """Return ``(code_verifier, code_challenge_s256)`` for OIDC PKCE."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _decode_jwt_payload_unverified(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, json.JSONDecodeError):
        return {}


def extract_roles_from_claims(claims: dict[str, Any], claim_names: list[str]) -> list[str]:
    """Collect unique role/group strings from configured OIDC claim keys."""
    collected: list[str] = []
    seen: set[str] = set()
    for key in claim_names:
        raw = claims.get(key)
        candidates: list[str] = []
        if isinstance(raw, str):
            candidates = [p.strip() for p in raw.split(",") if p.strip()]
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    val = item.get("name") or item.get("role") or ""
                    if str(val).strip():
                        candidates.append(str(val).strip())
                elif str(item).strip():
                    candidates.append(str(item).strip())
        for item in candidates:
            low = item.lower()
            if low not in seen:
                seen.add(low)
                collected.append(item)
    return collected


@dataclass
class OIDCIdentity:
    """Normalized identity claims retrieved from Authentik."""

    sub: str
    email: str
    display_name: str
    groups: list[str]


class AuthentikOIDCClient:
    """Lightweight OIDC client tailored for Authentik."""

    def __init__(
        self,
        issuer_url: str,
        client_id: str,
        client_secret: str = "",
        scopes: str = "openid profile email groups",
        role_claims: list[str] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.scopes = scopes
        self.role_claims = role_claims or ["roles", "groups", "entitlements"]
        self.timeout = timeout
        self._discovery_cache: dict[str, Any] | None = None
        self._discovery_cached_at: float = 0.0

    def discover(self, force: bool = False) -> dict[str, Any]:
        if (
            not force
            and self._discovery_cache is not None
            and (time.monotonic() - self._discovery_cached_at) < 3600.0
        ):
            return self._discovery_cache
        url = f"{self.issuer_url}/.well-known/openid-configuration"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url)
                resp.raise_for_status()
                meta = resp.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"OIDC discovery failed ({url}): {exc}") from exc
        self._discovery_cache = meta
        self._discovery_cached_at = time.monotonic()
        return meta

    def build_authorization_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
    ) -> str:
        meta = self.discover()
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": self.scopes,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{meta['authorization_endpoint']}?{urllib.parse.urlencode(params)}"

    def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        meta = self.discover()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.client_id,
            "code_verifier": code_verifier,
        }
        if self.client_secret:
            data["client_secret"] = self.client_secret
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(meta["token_endpoint"], data=data)
            resp.raise_for_status()
            return resp.json()

    def fetch_identity(self, access_token: str, id_token: str = "") -> OIDCIdentity:
        meta = self.discover()
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(
                meta["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {access_token}"},
            )
            resp.raise_for_status()
            userinfo_claims = resp.json()

        id_claims = _decode_jwt_payload_unverified(id_token) if id_token else {}
        merged_claims = {**id_claims, **userinfo_claims}

        roles_userinfo = extract_roles_from_claims(userinfo_claims, self.role_claims)
        roles_id = extract_roles_from_claims(id_claims, self.role_claims)
        combined_roles = extract_roles_from_claims(
            {"merged": [*roles_userinfo, *roles_id]},
            ["merged"],
        )

        sub = str(merged_claims.get("sub") or "")
        if not sub:
            raise ValueError("OIDC identity missing 'sub' claim.")
        email = str(merged_claims.get("email") or f"{sub}@local")
        display_name = str(
            merged_claims.get("name")
            or merged_claims.get("preferred_username")
            or email.split("@", 1)[0]
        )
        logger.info(
            "OIDC identity fetched for %s: extracted_roles=%s",
            email,
            combined_roles,
        )
        return OIDCIdentity(sub=sub, email=email, display_name=display_name, groups=combined_roles)

    def start_device_flow(self) -> dict[str, Any]:
        meta = self.discover()
        endpoint = meta.get("device_authorization_endpoint")
        if not endpoint:
            raise RuntimeError("OIDC provider does not advertise device_authorization_endpoint.")
        data = {"client_id": self.client_id, "scope": self.scopes}
        if self.client_secret:
            data["client_secret"] = self.client_secret
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(endpoint, data=data)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"OIDC device_authorization request failed: {exc}") from exc

    def poll_device_flow(self, device_code: str) -> tuple[str, dict[str, Any]]:
        meta = self.discover()
        data = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
            "client_id": self.client_id,
        }
        if self.client_secret:
            data["client_secret"] = self.client_secret
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(meta["token_endpoint"], data=data)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"OIDC device token poll request failed: {exc}") from exc
        if resp.status_code == 200:
            return "approved", resp.json()
        body: dict[str, Any] = {}
        try:
            body = resp.json()
        except ValueError:
            return "error", {"error": f"HTTP {resp.status_code}"}
        err = str(body.get("error") or "")
        if err == "authorization_pending":
            return "pending", body
        if err == "slow_down":
            return "slow_down", body
        return "error", body


def resolve_user_role(
    groups: list[str],
    allowed_groups: list[str],
    admin_groups: list[str],
    *,
    require_role: bool = True,
) -> str:
    """Validate Authentik role/group claims and return ``'admin'`` or ``'member'``."""
    group_set = {g.lower() for g in groups}
    admin_set = {g.lower() for g in admin_groups}
    allowed_set = {g.lower() for g in allowed_groups}

    if admin_set and (group_set & admin_set):
        return "admin"

    if allowed_set:
        if group_set & allowed_set:
            return "member"
        raise PermissionError(
            "Your OIDC account does not belong to an authorized ModelsHub role/group."
        )

    if require_role:
        raise PermissionError(
            "OIDC role check is enabled: user must belong to OIDC_ADMIN_GROUPS or OIDC_ALLOWED_GROUPS."
        )
    return "member"
