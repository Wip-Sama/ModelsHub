"""Tests for Fernet vault, log redaction, OIDC roles, PATs, Service Token, and Job JWT scoping."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from modelshub.cli.client import load_cli_config, save_cli_config
from modelshub.server.app import create_app
from modelshub.server.auth.oidc import extract_roles_from_claims, resolve_user_role
from modelshub.server.auth.tokens import mint_job_token
from modelshub.server.auth.vault import CredentialVault, SecretRedactor, mask_secret
from modelshub.server.config import HubSettings


def test_vault_redactor_and_oidc_roles() -> None:
    key = Fernet.generate_key().decode()
    vault = CredentialVault(key)
    enc = vault.encrypt_payload({"username": "alice", "secret": "super-secret-value-99"})
    assert "super-secret-value-99" not in enc
    assert vault.decrypt_payload(enc)["secret"] == "super-secret-value-99"

    other_vault = CredentialVault(Fernet.generate_key().decode())
    with pytest.raises(RuntimeError):
        other_vault.decrypt_payload(enc)

    assert mask_secret("abcdefghijkl") == "abcd...ijkl"
    assert mask_secret("short") == "***"

    redactor = SecretRedactor()
    redactor.register("super-secret-value-99")
    assert redactor.scrub("token=super-secret-value-99 ok") == "token=[REDACTED] ok"

    roles = extract_roles_from_claims(
        {"groups": ["Project-Admins", {"name": "ml-users"}], "roles": "extra,ml-users"},
        ["roles", "groups"],
    )
    assert "Project-Admins" in roles and "ml-users" in roles
    assert resolve_user_role(roles, ["ml-users"], ["project-admins"]) == "admin"
    assert resolve_user_role(["ml-users"], ["ml-users"], ["project-admins"]) == "member"
    with pytest.raises(PermissionError):
        resolve_user_role(["outsider"], ["ml-users"], ["project-admins"], require_role=True)


def test_service_token_and_job_jwt_isolation(tmp_path: Path) -> None:
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=False,
        hub_jwt_secret="test-jwt-secret-value-0123456789",
        hub_service_token="internal-mlflow-svc-token-xyz",
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    # Unauthenticated request rejected
    assert client.get("/api/me").status_code == 401

    # Service token can read/write storage, but CANNOT access admin or submit jobs
    svc_hdr = {"Authorization": "Bearer internal-mlflow-svc-token-xyz"}
    assert client.put("/api/storage/file/mlflow-artifacts/a.txt", content=b"ok", headers=svc_hdr).status_code == 200
    assert client.get("/api/admin/overview", headers=svc_hdr).status_code == 403
    assert (
        client.post(
            "/api/jobs/submit",
            json={"config_path": "cfg.yaml"},
            headers=svc_hdr,
        ).status_code
        == 403
    )

    # Job JWT can write ONLY under its own runs/<job_id>/ or checkpoints/<job_id>/
    job_tok = mint_job_token(
        jwt_secret=settings.hub_jwt_secret,
        job_id="kaggle-job-42",
        user_id="usr-1",
        ttl_seconds=600,
    )
    job_hdr = {"Authorization": f"Bearer {job_tok}"}
    assert client.put("/api/storage/file/runs/kaggle-job-42/metrics.json", content=b"{}", headers=job_hdr).status_code == 200
    assert client.put("/api/storage/file/checkpoints/kaggle-job-42/last.pt", content=b"w", headers=job_hdr).status_code == 200
    assert client.put("/api/storage/file/runs/other-job/metrics.json", content=b"{}", headers=job_hdr).status_code == 403
    assert client.get("/api/me", headers=job_hdr).status_code == 403

    # Service token cannot touch per-user credentials (returns clean 403, never 500 FK error)
    assert client.get("/api/credentials", headers=svc_hdr).status_code == 403
    r_cred = client.put(
        "/api/credentials/colab",
        json={"adc_json": {"client_id": "abc", "refresh_token": "tok"}},
        headers=svc_hdr,
    )
    assert r_cred.status_code == 403
    assert "HUB_SERVICE_TOKEN" in r_cred.json()["detail"]


def test_load_cli_config_prefers_saved_pat_over_legacy_hub_api_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "credentials.json"
    save_cli_config("https://hub.example.com", "mhub_pat_personal123", config_path=cfg_path)
    monkeypatch.delenv("HUB_TOKEN", raising=False)
    monkeypatch.setenv("HUB_URL", "https://hub.example.com")
    monkeypatch.setenv("HUB_API_TOKEN", "legacy-service-token")

    url, tok = load_cli_config(config_path=cfg_path)
    assert url == "https://hub.example.com"
    assert tok == "mhub_pat_personal123"

    # Explicit HUB_TOKEN still overrides saved PAT
    monkeypatch.setenv("HUB_TOKEN", "mhub_pat_override999")
    _, tok2 = load_cli_config(config_path=cfg_path)
    assert tok2 == "mhub_pat_override999"
