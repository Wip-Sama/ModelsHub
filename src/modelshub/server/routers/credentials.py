"""Per-user encrypted credential management routes (Kaggle, Colab ADC, MLflow, GitHub)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from modelshub.server.auth.deps import AuthContext, get_current_user, get_db
from modelshub.server.auth.vault import CredentialVault, SecretRedactor, mask_secret
from modelshub.server.compute.colab import ColabDispatcher
from modelshub.server.compute.kaggle import KaggleDispatcher
from modelshub.server.db import HubDatabase, utc_now_iso
from modelshub.server.schemas import (
    CredentialProvider,
    CredentialStatusResponse,
    CredentialUpsertRequest,
)

router = APIRouter(prefix="/api/credentials", tags=["credentials"])
PROVIDERS: tuple[CredentialProvider, ...] = ("kaggle", "colab", "mlflow", "github")


def _vault(request: Request) -> CredentialVault:
    return request.app.state.vault


def _redactor(request: Request) -> SecretRedactor:
    return request.app.state.redactor


def _require_human_user(user: AuthContext) -> None:
    if user.auth_method == "service":
        raise HTTPException(
            status_code=403,
            detail=(
                "Per-user credentials require a personal PAT or Web UI session, not "
                "HUB_SERVICE_TOKEN / HUB_API_TOKEN. Run 'modelshub auth login' "
                "(and unset legacy HUB_API_TOKEN in .env if present)."
            ),
        )


@router.get("", response_model=list[CredentialStatusResponse])
def list_credentials(
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> list[CredentialStatusResponse]:
    """Return masked status for all per-user providers. Never returns decrypted secrets."""
    _require_human_user(user)
    rows = db.fetch_all("SELECT * FROM user_credentials WHERE user_id = ?", (user.user_id,))
    by_provider = {r["provider"]: r for r in rows}
    results: list[CredentialStatusResponse] = []
    for provider in PROVIDERS:
        row = by_provider.get(provider)
        if not row:
            results.append(CredentialStatusResponse(provider=provider, configured=False))
            continue
        results.append(
            CredentialStatusResponse(
                provider=provider,
                configured=True,
                username=row["username"],
                masked_hint=row["masked_hint"],
                last_verified_at=row["last_verified_at"],
                verification_status=row["verification_status"],
                verification_message=row["verification_message"],
                updated_at=row["updated_at"],
            )
        )
    return results


@router.put("/{provider}", response_model=CredentialStatusResponse)
def upsert_credential(
    provider: CredentialProvider,
    payload: CredentialUpsertRequest,
    request: Request,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> CredentialStatusResponse:
    _require_human_user(user)
    vault = _vault(request)
    redactor = _redactor(request)

    to_store: dict[str, Any] = {"username": payload.username.strip()}
    hint_source = payload.secret.strip()

    if provider == "colab":
        adc_obj = payload.adc_json
        if adc_obj is None and payload.secret.strip():
            try:
                adc_obj = json.loads(payload.secret)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail=f"Colab ADC must be valid JSON: {exc}") from exc
        if not isinstance(adc_obj, dict) or not (adc_obj.get("client_id") or adc_obj.get("refresh_token")):
            raise HTTPException(
                status_code=400,
                detail="Colab ADC JSON must contain 'client_id' or 'refresh_token'.",
            )
        to_store["adc_json"] = adc_obj
        hint_source = str(adc_obj.get("client_id") or adc_obj.get("type") or "adc.json")
        redactor.register(str(adc_obj.get("client_secret") or ""))
        redactor.register(str(adc_obj.get("refresh_token") or ""))
    elif provider == "kaggle":
        if not payload.username.strip():
            raise HTTPException(status_code=400, detail="Kaggle username is required.")
        if not (payload.secret.strip() or payload.legacy_key.strip()):
            raise HTTPException(status_code=400, detail="Provide KAGGLE_API_TOKEN or legacy KAGGLE_KEY.")
        to_store["secret"] = payload.secret.strip()
        to_store["legacy_key"] = payload.legacy_key.strip()
        hint_source = payload.secret.strip() or payload.legacy_key.strip()
        redactor.register_many([to_store["secret"], to_store["legacy_key"]])
    elif provider == "mlflow":
        if not payload.username.strip() or not payload.secret.strip():
            raise HTTPException(status_code=400, detail="MLflow username and Access Key are required.")
        to_store["secret"] = payload.secret.strip()
        redactor.register(to_store["secret"])
    else:  # github
        if not payload.secret.strip():
            raise HTTPException(status_code=400, detail="GitHub PAT is required.")
        to_store["secret"] = payload.secret.strip()
        redactor.register(to_store["secret"])

    encrypted = vault.encrypt_payload(to_store)
    masked = mask_secret(hint_source)
    now = utc_now_iso()
    existing = db.fetch_one(
        "SELECT id FROM user_credentials WHERE user_id = ? AND provider = ?",
        (user.user_id, provider),
    )
    if existing:
        db.execute(
            """
            UPDATE user_credentials
            SET username = ?, masked_hint = ?, encrypted_payload = ?,
                verification_status = 'unverified', verification_message = '', updated_at = ?
            WHERE id = ?
            """,
            (payload.username.strip(), masked, encrypted, now, existing["id"]),
        )
    else:
        db.execute(
            """
            INSERT INTO user_credentials (
                id, user_id, provider, username, masked_hint, encrypted_payload,
                verification_status, verification_message, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'unverified', '', ?)
            """,
            (
                f"cred-{uuid.uuid4().hex[:12]}",
                user.user_id,
                provider,
                payload.username.strip(),
                masked,
                encrypted,
                now,
            ),
        )

    return CredentialStatusResponse(
        provider=provider,
        configured=True,
        username=payload.username.strip(),
        masked_hint=masked,
        verification_status="unverified",
        updated_at=now,
    )


@router.delete("/{provider}")
def delete_credential(
    provider: CredentialProvider,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    _require_human_user(user)
    changed = db.execute(
        "DELETE FROM user_credentials WHERE user_id = ? AND provider = ?",
        (user.user_id, provider),
    )
    if changed == 0:
        raise HTTPException(status_code=404, detail=f"No stored credential for provider '{provider}'.")
    return {"ok": True, "provider": provider}


@router.post("/{provider}/test")
def test_credential(
    provider: CredentialProvider,
    request: Request,
    user: AuthContext = Depends(get_current_user),
    db: HubDatabase = Depends(get_db),
) -> dict[str, Any]:
    _require_human_user(user)
    row = db.fetch_one(
        "SELECT * FROM user_credentials WHERE user_id = ? AND provider = ?",
        (user.user_id, provider),
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"Provider '{provider}' is not configured.")
    creds = _vault(request).decrypt_payload(row["encrypted_payload"])
    if row["username"] and not creds.get("username"):
        creds["username"] = row["username"]

    if provider == "kaggle":
        kaggle: KaggleDispatcher = request.app.state.kaggle
        res = kaggle.test_credentials(user.user_id, creds)
    elif provider == "colab":
        colab: ColabDispatcher = request.app.state.colab
        res = colab.test_credentials(user.user_id, creds)
    elif provider == "mlflow":
        res = {"ok": bool(creds.get("username") and creds.get("secret")), "message": "MLflow credentials stored."}
    else:
        res = {"ok": bool(creds.get("secret")), "message": "GitHub PAT stored."}

    now = utc_now_iso()
    db.execute(
        """
        UPDATE user_credentials
        SET last_verified_at = ?, verification_status = ?, verification_message = ?
        WHERE id = ?
        """,
        (now, "ok" if res["ok"] else "failed", str(res["message"])[:300], row["id"]),
    )
    return {"provider": provider, **res, "verified_at": now}
