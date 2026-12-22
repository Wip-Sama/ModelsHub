"""FastAPI application factory for ModelsHub (with lifespan maintenance, S3/FTP/Local & multi-channel alerts)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from modelshub import __version__
from modelshub.server.auth.oidc import AuthentikOIDCClient
from modelshub.server.auth.vault import CredentialVault, SecretRedactor
from modelshub.server.compute.colab import ColabDispatcher
from modelshub.server.compute.kaggle import KaggleDispatcher
from modelshub.server.compute.manager import JobManager
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase
from modelshub.server.maintenance import run_maintenance_cycle
from modelshub.server.notifications.dispatcher import NotificationDispatcher
from modelshub.server.notifications.telegram import TelegramNotifier
from modelshub.server.notifications.webhooks import (
    DiscordWebhookNotifier,
    GenericWebhookNotifier,
)
from modelshub.server.routers import (
    admin,
    auth,
    compute,
    credentials,
    datasets,
    jobs,
    mlflow_proxy,
    notifications,
    repo,
    storage,
)
from modelshub.storage.backends import (
    FTPStorageBackend,
    LocalDirBackend,
    StorageBackend,
)
from modelshub.storage.cache import ArchiveCache
from modelshub.storage.meta_cache import StorageMetadataCache
from modelshub.storage.s3 import S3StorageBackend

logger = logging.getLogger(__name__)


def _build_default_storage(settings: HubSettings) -> StorageBackend:
    mode = settings.storage_backend.strip().lower()
    if mode == "local" or (mode == "auto" and settings.hub_local_storage_dir.strip()):
        target = settings.hub_local_storage_dir.strip() or str(settings.hub_data_dir / "local_storage")
        return LocalDirBackend(target)
    if mode == "s3" or (mode == "auto" and settings.s3_bucket.strip()):
        return S3StorageBackend(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            prefix=settings.s3_prefix,
            addressing_style=settings.s3_addressing_style,
        )
    if mode == "ftp" or (mode == "auto" and settings.effective_ftp_host and settings.effective_ftp_user):
        return FTPStorageBackend(
            host=settings.effective_ftp_host,
            user=settings.effective_ftp_user,
            password=settings.effective_ftp_pass,
            port=settings.effective_ftp_port,
            base_dir=settings.effective_ftp_base_dir,
            use_tls=settings.effective_ftp_tls,
        )
    fallback = settings.hub_data_dir / "local_storage"
    logger.warning(
        "No remote storage backend configured; using local fallback at %s",
        fallback,
    )
    return LocalDirBackend(fallback)


def create_app(
    *,
    settings: HubSettings | None = None,
    storage_backend: StorageBackend | None = None,
    oidc_client: AuthentikOIDCClient | None = None,
    telegram_notifier: TelegramNotifier | None = None,
    kaggle_runner: Any | None = None,
    colab_runner: Any | None = None,
) -> FastAPI:
    """Construct and wire the ``modelshub`` FastAPI application."""
    cfg = settings or HubSettings()
    cfg.hub_data_dir.mkdir(parents=True, exist_ok=True)
    (cfg.hub_data_dir / "users").mkdir(parents=True, exist_ok=True)
    (cfg.hub_data_dir / "jobs").mkdir(parents=True, exist_ok=True)
    (cfg.hub_data_dir / "logs").mkdir(parents=True, exist_ok=True)

    db = HubDatabase(cfg.hub_data_dir / "hub.db")
    allow_fallback = cfg.hub_allow_dev_auth or not bool(cfg.oidc_configured)
    vault = CredentialVault(cfg.hub_encryption_key, allow_dev_fallback=allow_fallback)
    redactor = SecretRedactor()
    redactor.register_many(
        [
            cfg.oidc_client_secret,
            cfg.effective_ftp_pass,
            cfg.s3_secret_access_key,
            cfg.github_token,
            cfg.hub_jwt_secret,
            cfg.hub_service_token,
            cfg.telegram_bot_token,
            cfg.discord_webhook_url,
            cfg.webhook_secret,
            cfg.kaggle_api_token,
            cfg.mlflow_tracking_password,
        ]
    )

    jwt_secret = cfg.hub_jwt_secret.strip()
    if not jwt_secret:
        if not allow_fallback:
            raise RuntimeError("HUB_JWT_SECRET must be set in production.")
        jwt_secret = secrets.token_hex(32)
        logger.warning("HUB_JWT_SECRET unset; generated ephemeral secret for this process.")

    backend = storage_backend or _build_default_storage(cfg)
    max_cache_bytes = int(cfg.hub_cache_max_gb * (1024**3)) if cfg.hub_cache_max_gb > 0 else None
    archive_cache = ArchiveCache(
        cfg.hub_data_dir / "cache",
        cacheable_prefixes=(
            cfg.storage_datasets_prefix,
            cfg.storage_feature_packs_prefix,
            cfg.storage_splits_prefix,
        ),
        max_bytes=max_cache_bytes,
        artifact_max_file_bytes=cfg.hub_artifact_cache_max_file_mb * 1024 * 1024,
    )
    meta_cache = StorageMetadataCache(ttl_seconds=float(cfg.hub_meta_cache_ttl_sec))

    resolved_oidc = oidc_client
    if resolved_oidc is None and cfg.oidc_configured:
        resolved_oidc = AuthentikOIDCClient(
            issuer_url=cfg.oidc_issuer_url,
            client_id=cfg.oidc_client_id,
            client_secret=cfg.oidc_client_secret,
            scopes=cfg.oidc_scopes,
            role_claims=cfg.role_claims_list,
        )

    kaggle_disp = KaggleDispatcher(
        data_dir=cfg.hub_data_dir,
        slots_per_user=cfg.kaggle_slots_per_user,
        slug_prefix=cfg.kaggle_slug_prefix,
        command_runner=kaggle_runner,
    )
    colab_disp = ColabDispatcher(
        data_dir=cfg.hub_data_dir,
        auth_flag=cfg.colab_cli_auth,
        command_runner=colab_runner,
    )
    resolved_telegram = telegram_notifier or TelegramNotifier(
        project_name=cfg.hub_project_name,
        bot_token=cfg.telegram_bot_token,
        default_chat_id=cfg.telegram_default_chat_id,
        hub_public_url=cfg.normalized_public_url,
        api_base=cfg.telegram_api_base,
    )
    discord_notifier = DiscordWebhookNotifier(
        project_name=cfg.hub_project_name,
        default_webhook_url=cfg.discord_webhook_url,
        hub_public_url=cfg.normalized_public_url,
    )
    generic_webhook = GenericWebhookNotifier(
        project_name=cfg.hub_project_name,
        default_webhook_url=cfg.webhook_url,
        webhook_secret=cfg.webhook_secret,
        hub_public_url=cfg.normalized_public_url,
    )
    dispatcher = NotificationDispatcher(
        telegram=resolved_telegram,
        discord=discord_notifier,
        webhook=generic_webhook,
    )
    job_mgr = JobManager(
        db=db,
        settings=cfg,
        vault=vault,
        redactor=redactor,
        storage=backend,
        kaggle=kaggle_disp,
        colab=colab_disp,
        jwt_secret=jwt_secret,
        notifier=dispatcher,  # type: ignore[arg-type]
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async def _maintenance_loop() -> None:
            interval_sec = max(60, cfg.hub_maintenance_interval_minutes * 60)
            while True:
                await asyncio.sleep(interval_sec)
                try:
                    await asyncio.to_thread(
                        run_maintenance_cycle,
                        db=db,
                        archive_cache=archive_cache,
                        logs_dir=cfg.hub_data_dir / "logs",
                        log_retention_days=cfg.hub_log_retention_days,
                    )
                except Exception as exc:
                    logger.warning("Background maintenance cycle error: %s", exc)

        task = asyncio.create_task(_maintenance_loop())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if isinstance(backend, FTPStorageBackend):
                backend.close_pool()

    app = FastAPI(title=cfg.hub_project_name, version=__version__, lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = db
    app.state.vault = vault
    app.state.redactor = redactor
    app.state.jwt_secret = jwt_secret
    app.state.storage = backend
    app.state.archive_cache = archive_cache
    app.state.meta_cache = meta_cache
    app.state.oidc_client = resolved_oidc
    app.state.telegram = resolved_telegram
    app.state.notifier = dispatcher
    app.state.pkce_states = {}
    app.state.cli_login_requests = {}
    app.state.kaggle = kaggle_disp
    app.state.colab = colab_disp
    app.state.job_manager = job_mgr

    @app.api_route("/health", methods=["GET", "HEAD"])
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "modelshub",
            "project_name": cfg.hub_project_name,
            "version": __version__,
        }

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(credentials.router)
    app.include_router(notifications.router)
    app.include_router(storage.router)
    app.include_router(datasets.router)
    app.include_router(repo.router)
    app.include_router(mlflow_proxy.router)
    app.include_router(jobs.router)
    app.include_router(compute.router)

    static_dir: Path = cfg.hub_static_dir
    if static_dir.is_dir() and (static_dir / "index.html").is_file():
        assets_dir = static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def spa_fallback(full_path: str):
            if full_path.startswith(("api/", "auth/")):
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            candidate = (static_dir / full_path).resolve()
            if (
                full_path
                and str(candidate).startswith(str(static_dir.resolve()))
                and candidate.is_file()
            ):
                return FileResponse(str(candidate))
            return FileResponse(str(static_dir / "index.html"))
    else:

        @app.get("/")
        def root_info() -> dict[str, str]:
            return {
                "service": "modelshub",
                "project_name": cfg.hub_project_name,
                "status": "ok",
                "note": "Frontend static bundle not built yet.",
            }

        @app.get("/{full_path:path}")
        def missing_api_fallback(full_path: str) -> JSONResponse:
            raise HTTPException(status_code=404, detail="Not found")

    return app


def get_asgi_app() -> FastAPI:
    """ASGI factory entrypoint for Uvicorn."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    return create_app()
