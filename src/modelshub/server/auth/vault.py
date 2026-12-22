"""Fernet-encrypted credential vault, secret masking, and log redaction helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)


def mask_secret(value: str) -> str:
    """Return a non-sensitive masked display hint for a secret value."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "***"
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def _coerce_fernet_key(raw_key: str, *, allow_ephemeral_fallback: bool) -> bytes:
    candidate = raw_key.strip()
    if not candidate:
        if not allow_ephemeral_fallback:
            raise RuntimeError(
                "HUB_ENCRYPTION_KEY is not configured. Generate one with: "
                "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )
        logger.warning("HUB_ENCRYPTION_KEY unset; using deterministic dev-only Fernet key.")
        digest = hashlib.sha256(b"modelshub-dev-only-key").digest()
        return base64.urlsafe_b64encode(digest)

    raw_bytes = candidate.encode("utf-8")
    try:
        Fernet(raw_bytes)
        return raw_bytes
    except (ValueError, TypeError):
        digest = hashlib.sha256(raw_bytes).digest()
        return base64.urlsafe_b64encode(digest)


class CredentialVault:
    """Encrypts and decrypts per-user credential payloads at rest using Fernet."""

    def __init__(self, encryption_key: str, *, allow_dev_fallback: bool = False) -> None:
        key_bytes = _coerce_fernet_key(encryption_key, allow_ephemeral_fallback=allow_dev_fallback)
        self._fernet = Fernet(key_bytes)

    def encrypt_payload(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(raw).decode("utf-8")

    def decrypt_payload(self, token: str) -> dict[str, Any]:
        try:
            raw = self._fernet.decrypt(token.encode("utf-8"))
        except InvalidToken as exc:
            raise RuntimeError(
                "Failed to decrypt stored credential (check HUB_ENCRYPTION_KEY)."
            ) from exc
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise RuntimeError("Decrypted credential payload must be a JSON object.")
        return data


class SecretRedactor:
    """Thread-safe log redactor replacing registered secret substrings with ``[REDACTED]``."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()

    def register(self, value: str | None) -> None:
        if not value:
            return
        cleaned = value.strip()
        if len(cleaned) >= 8:
            with self._lock:
                self._secrets.add(cleaned)

    def register_many(self, values: list[str | None]) -> None:
        for val in values:
            self.register(val)

    def scrub(self, text: str) -> str:
        if not text:
            return text
        with self._lock:
            ordered = sorted(self._secrets, key=len, reverse=True)
        out = text
        for secret in ordered:
            if secret in out:
                out = out.replace(secret, "[REDACTED]")
        return out
