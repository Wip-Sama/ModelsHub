"""Typed configuration for the ModelsHub server with generic and legacy Aruba env aliases."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class HubSettings(BaseSettings):
    """Environment-driven settings for ``modelshub`` server."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Project branding & defaults (1A: one project-agnostic stack per project)
    hub_project_name: str = Field(default="ModelsHub")
    default_entrypoint: str = Field(default="train")
    default_branch: str = Field(default="main")
    hub_leaderboard_metrics: str = Field(default="")

    # Core server paths & URLs
    hub_data_dir: Path = Field(default=Path("/data"))
    hub_public_url: str = Field(default="http://127.0.0.1:8080")
    hub_static_dir: Path = Field(default=Path("/app/static"))
    hub_encryption_key: str = Field(default="")
    hub_jwt_secret: str = Field(default="")
    hub_service_token: str = Field(default="")
    hub_allow_dev_auth: bool = Field(default=False)
    session_cookie_name: str = Field(default="modelshub_session")
    session_ttl_seconds: int = Field(default=60 * 60 * 24 * 14)
    bootstrap_ticket_ttl_sec: int = Field(default=43200)

    # Authentik OIDC
    oidc_issuer_url: str = Field(default="")
    oidc_client_id: str = Field(default="")
    oidc_client_secret: str = Field(default="")
    oidc_scopes: str = Field(default="openid profile email groups")
    oidc_role_claims: str = Field(default="roles,groups,entitlements")
    oidc_allowed_groups: str = Field(default="")
    oidc_admin_groups: str = Field(default="modelshub-admins,authentik Admins")
    oidc_require_role: bool = Field(default=True)

    # Telegram, Discord & Generic Webhook Notifications
    telegram_bot_token: str = Field(default="")
    telegram_default_chat_id: str = Field(default="")
    telegram_api_base: str = Field(default="https://api.telegram.org")
    discord_webhook_url: str = Field(default="")
    webhook_url: str = Field(default="")
    webhook_secret: str = Field(default="")

    # Automated Maintenance & Cache Cap
    hub_cache_max_gb: float = Field(default=0.0, ge=0.0)
    hub_artifact_cache_max_file_mb: int = Field(default=25, ge=0)
    hub_meta_cache_ttl_sec: int = Field(default=45, ge=0)
    hub_log_retention_days: int = Field(default=30, ge=0)
    hub_maintenance_interval_minutes: int = Field(default=60, ge=1)

    # Storage: Auto | Local | S3/R2/MinIO | Generic FTP/FTPS + Public HTTPS direct reads
    storage_backend: str = Field(default="auto")
    hub_local_storage_dir: str = Field(default="")
    s3_bucket: str = Field(default="")
    s3_endpoint_url: str = Field(default="")
    s3_region: str = Field(default="auto")
    s3_access_key_id: str = Field(default="")
    s3_secret_access_key: str = Field(default="")
    s3_prefix: str = Field(default="")
    s3_addressing_style: str = Field(default="path")
    ftp_host: str = Field(default="")
    ftp_port: int | None = Field(default=None)
    ftp_user: str = Field(default="")
    ftp_pass: str = Field(default="")
    ftp_base_dir: str = Field(default="")
    ftp_tls: bool | None = Field(default=None)
    storage_public_base_url: str = Field(default="")

    # Backward-compatible Aruba env aliases
    aruba_ftp_host: str = Field(default="")
    aruba_ftp_port: int = Field(default=21)
    aruba_ftp_user: str = Field(default="")
    aruba_ftp_pass: str = Field(default="")
    aruba_ftp_base_dir: str = Field(default="/modelshub")
    aruba_ftp_tls: bool = Field(default=True)
    aruba_public_base_url: str = Field(default="")

    # Default storage folder prefixes
    storage_datasets_prefix: str = Field(default="datasets")
    storage_splits_prefix: str = Field(default="splits")
    storage_feature_packs_prefix: str = Field(default="feature-packs")
    storage_runs_prefix: str = Field(default="runs")
    storage_checkpoints_prefix: str = Field(default="checkpoints")

    # Repository & MLflow defaults
    repo_url: str = Field(default="")
    github_token: str = Field(default="")
    mlflow_tracking_uri: str = Field(default="")
    mlflow_tracking_username: str = Field(default="")
    mlflow_tracking_password: str = Field(default="")

    # Compute defaults & optional server-wide solo fallback
    colab_cli_auth: str = Field(default="adc")
    kaggle_slots_per_user: int = Field(default=2, ge=1, le=2)
    kaggle_slug_prefix: str = Field(default="modelshub-train")
    kaggle_username: str = Field(default="")
    kaggle_api_token: str = Field(default="")

    @property
    def effective_ftp_host(self) -> str:
        return (self.ftp_host or self.aruba_ftp_host).strip()

    @property
    def effective_ftp_port(self) -> int:
        return int(self.ftp_port if self.ftp_port is not None else self.aruba_ftp_port)

    @property
    def effective_ftp_user(self) -> str:
        return (self.ftp_user or self.aruba_ftp_user).strip()

    @property
    def effective_ftp_pass(self) -> str:
        return (self.ftp_pass or self.aruba_ftp_pass).strip()

    @property
    def effective_ftp_base_dir(self) -> str:
        return (self.ftp_base_dir or self.aruba_ftp_base_dir or "/modelshub").strip()

    @property
    def effective_ftp_tls(self) -> bool:
        return bool(self.ftp_tls if self.ftp_tls is not None else self.aruba_ftp_tls)

    @property
    def effective_public_base_url(self) -> str:
        return (self.storage_public_base_url or self.aruba_public_base_url).strip().rstrip("/")

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer_url.strip() and self.oidc_client_id.strip())

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token.strip())

    @property
    def role_claims_list(self) -> list[str]:
        return [c.strip() for c in self.oidc_role_claims.split(",") if c.strip()]

    @property
    def allowed_groups_list(self) -> list[str]:
        return [g.strip() for g in self.oidc_allowed_groups.split(",") if g.strip()]

    @property
    def admin_groups_list(self) -> list[str]:
        return [g.strip() for g in self.oidc_admin_groups.split(",") if g.strip()]

    @property
    def leaderboard_metrics_list(self) -> list[str]:
        return [m.strip() for m in self.hub_leaderboard_metrics.split(",") if m.strip()]

    @property
    def normalized_public_url(self) -> str:
        return self.hub_public_url.strip().rstrip("/")

    @property
    def secure_cookies(self) -> bool:
        return self.normalized_public_url.lower().startswith("https://")
