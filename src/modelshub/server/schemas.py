"""Pydantic request and response schemas for the ModelsHub API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from modelshub.storage.backends import normalize_posix_path

CredentialProvider = Literal["kaggle", "colab", "mlflow", "github"]
PackKind = Literal["feature_pack", "split", "dataset"]
JobBackend = Literal["kaggle", "colab"]
RunnerMode = Literal["contract", "dataset"]
TokenScope = Literal["read", "jobs:write", "storage:write", "admin"]


class UserPreferencesUpdate(BaseModel):
    default_backend: JobBackend | None = None
    default_gpu: str | None = None
    default_kaggle_dataset_sources: list[str] | None = None
    default_mlflow_experiment: str | None = None
    telegram_chat_id: str | None = None
    telegram_notify_complete: bool | None = None
    telegram_notify_fail: bool | None = None
    telegram_notify_stop: bool | None = None
    telegram_notify_submit: bool | None = None
    discord_webhook_url: str | None = None
    webhook_url: str | None = None


class UserResponse(BaseModel):
    id: str
    email: str
    display_name: str
    role: str
    oidc_groups: list[str] = Field(default_factory=list)
    preferences: dict[str, Any] = Field(default_factory=dict)
    auth_method: str = "session"
    scopes: list[str] = Field(default_factory=list)


class TokenCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    scopes: list[TokenScope] = Field(
        default_factory=lambda: ["read", "jobs:write", "storage:write"]
    )
    expires_days: int | None = Field(default=90, ge=1, le=365)


class TokenCreateResponse(BaseModel):
    id: str
    name: str
    token_prefix: str
    token: str
    scopes: list[str]
    expires_at: float | None
    created_at: str


class TokenInfoResponse(BaseModel):
    id: str
    name: str
    token_prefix: str
    scopes: list[str]
    expires_at: float | None
    revoked_at: str | None
    last_used_at: str | None
    created_at: str


class CredentialUpsertRequest(BaseModel):
    """Per-user provider credential payload (encrypted at rest via Fernet)."""

    username: str = Field(default="")
    secret: str = Field(default="")
    legacy_key: str = Field(default="")
    adc_json: dict[str, Any] | None = Field(default=None)


class CredentialStatusResponse(BaseModel):
    provider: CredentialProvider
    configured: bool
    username: str = ""
    masked_hint: str = ""
    last_verified_at: str | None = None
    verification_status: str = "not_configured"
    verification_message: str = ""
    updated_at: str | None = None


class PackRegisterRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1, max_length=40)
    kind: PackKind = "feature_pack"
    sha256: str = Field(default="")
    split_hash: str = Field(default="")
    size_bytes: int = Field(default=0, ge=0)
    remote_key: str = Field(..., min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PackResponse(BaseModel):
    id: str
    name: str
    version: str
    kind: PackKind
    sha256: str
    split_hash: str
    size_bytes: int
    remote_key: str
    public_url: str
    metadata: dict[str, Any]
    created_by: str
    created_at: str


class JobSubmitRequest(BaseModel):
    backend: JobBackend = "kaggle"
    gpu: str | None = None
    model_family: str = Field(default="custom", min_length=1, max_length=80)
    runner_mode: RunnerMode = "contract"
    entrypoint: str | None = Field(default=None, max_length=160)
    config_path: str = Field(..., min_length=1)
    overrides: list[str] = Field(default_factory=list)
    git_branch: str | None = Field(default=None)
    git_commit: str = Field(default="")
    dataset_spec: str | None = None
    batches: list[str] = Field(default_factory=list)
    gdrive_cache_dir: str | None = None
    feature_pack_spec: str | None = None
    split_spec: str | None = None
    split_hash: str = Field(default="")
    kaggle_dataset_sources: list[str] = Field(default_factory=list)
    max_runtime_minutes: int = Field(default=660, ge=1, le=1440)
    resume_checkpoint_remote: str | None = None
    resume_run_id: str | None = None
    parent_job_id: str | None = None
    kaggle_slot: str | None = None

    @field_validator("config_path", mode="before")
    @classmethod
    def _norm_config(cls, value: Any) -> Any:
        if isinstance(value, str):
            return normalize_posix_path(value)
        return value

    @field_validator("resume_checkpoint_remote", mode="before")
    @classmethod
    def _norm_resume_ckpt(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip():
            return normalize_posix_path(value)
        return value


class SweepSubmitRequest(BaseModel):
    base: JobSubmitRequest
    grid: list[list[str]] = Field(..., min_length=1, max_length=12)


class JobHeartbeatRequest(BaseModel):
    status: str | None = None
    epoch: int | None = None
    total_epochs: int | None = None
    eta_sec: float | None = None
    gpu_name: str | None = None
    gpu_mem_mb: float | None = None
    latest_metrics: dict[str, float] = Field(default_factory=dict)
    summary_metrics: dict[str, Any] = Field(default_factory=dict)
    mlflow_run_id: str | None = None
    mlflow_url: str | None = None
    error: str | None = None


class JobLogsAppendRequest(BaseModel):
    content: str = Field(..., max_length=512_000)


class JobArtifactRegisterRequest(BaseModel):
    kind: Literal["checkpoint", "eval_predictions", "metrics", "config", "plot"]
    remote_key: str
    size_bytes: int = Field(default=0, ge=0)
    sha256: str = Field(default="")


class JobPruneRequest(BaseModel):
    statuses: list[str] | None = None
    backend: JobBackend | None = None
    all: bool = False
    keep_latest: int = Field(default=0, ge=0)


class BootstrapRedeemRequest(BaseModel):
    ticket: str = Field(..., min_length=8)


class DeviceFlowPollRequest(BaseModel):
    device_code: str = Field(..., min_length=4)
    token_name: str = Field(default="cli-device-login", min_length=1, max_length=100)


class CliLoginStartRequest(BaseModel):
    token_name: str = Field(default="cli-login", min_length=1, max_length=100)
    client_host: str = Field(default="", max_length=120)


class CliLoginPollRequest(BaseModel):
    request_id: str = Field(..., min_length=8)
    poll_secret: str = Field(..., min_length=8)


class TelegramTestRequest(BaseModel):
    chat_id: str | None = None


class NotificationTestRequest(BaseModel):
    channel: Literal["telegram", "discord", "webhook"] = "telegram"
    target: str | None = None
