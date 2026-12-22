# Server Subsystem Context

Covers `src/modelshub/server/` (requires `modelshub[server]` extra).

## Architecture

- **App Factory (`app.py`):** `create_app(...)` wires `HubSettings`, `HubDatabase` (SQLite WAL), `CredentialVault` (Fernet), `SecretRedactor`, `StorageBackend`, `ArchiveCache`, `AuthentikOIDCClient`, `KaggleDispatcher`, `ColabDispatcher`, `TelegramNotifier`, and `JobManager`, attaches routers, and serves the built React SPA from `HUB_STATIC_DIR`.
- **Config (`config.py`):** `HubSettings(BaseSettings)` loads `.env` case-insensitively. Generic `FTP_*` and `STORAGE_PUBLIC_BASE_URL` take precedence with automatic fallback to `ARUBA_FTP_*` and `ARUBA_PUBLIC_BASE_URL`.
- **Database (`db.py`):** Thread-safe SQLite in WAL mode with foreign keys enabled and idempotent startup migrations (`PRAGMA table_info` checks). Tables: `users`, `sessions`, `api_tokens`, `user_credentials`, `bootstrap_tickets`, `feature_packs`, `jobs`, `job_artifacts`.

## Auth Precedence (`auth/deps.py`)

Evaluated in strict order on every protected request:
1. **Bearer PAT (`mhub_pat_...`):** SHA-256 lookup in `api_tokens`; enforces non-revoked, unexpired, and requested scopes.
2. **Bearer Service Token (`HUB_SERVICE_TOKEN`):** Constant-time `hmac.compare_digest`; grants `["read", "storage:write"]` ONLY (used by internal `mlflow` container). Never grants `admin` or `jobs:write`.
3. **Bearer Job JWT (HS256):** Only accepted on `get_current_actor_allow_job` routes (storage read/write under job's run/checkpoint prefix, pack lookup, and matching-`job_id` heartbeat/logs/artifacts).
4. **HttpOnly Session Cookie (`modelshub_session`):** SHA-256 lookup in `sessions`.
5. **Dev Preview Mode:** Only active when `HUB_ALLOW_DEV_AUTH=true` AND OIDC is NOT configured.

## Per-User Isolation & Compute (`compute/`)

- Every user's decrypted credentials are materialized only inside `/data/users/<user_id>/{kaggle,gcloud,home}` (`0600` permissions for ADC JSON).
- **Kaggle:** Auto-selects idle slot (`<user>/<slug_prefix>-slot1` or `slot2`), pushes private GPU kernel with single-use 12h bootstrap ticket.
- **Colab:** Runs `colab --auth adc new/exec` with isolated `CLOUDSDK_CONFIG`/`HOME` and guaranteed `finally: colab stop` to protect Compute Units.
- **Fallback Creds:** If a user has no personal credential stored and server-wide env credentials (`KAGGLE_API_TOKEN` / `GITHUB_TOKEN`) are configured, solo deployments can optionally fall back cleanly.

## Route Groups (`routers/`)

- `auth.py`: `/auth/login`, `/auth/callback`, `/auth/logout`, `/api/auth/config`, `/api/auth/device/{start,poll}`, `/api/me`, `/api/me/preferences`, `/api/tokens`
- `credentials.py`: `/api/credentials`, `/api/credentials/{provider}`, `/api/credentials/{provider}/test`
- `storage.py`: `/api/storage/file/{path}` (HEAD/GET/PUT/DELETE), `/api/storage/list/{dir}`, `/api/storage/list-entries`, `/api/storage/test-write`, `/api/storage/init-storage` (and `/api/storage/init-aruba` alias), `/api/cache`, `/api/packs` (and `/api/feature-packs` alias)
- `jobs.py`: `/api/jobs/submit`, `/api/jobs/sweep`, `/api/jobs/redeem-bootstrap`, `/api/jobs`, `/api/jobs/prune`, `/api/leaderboard`, `/api/jobs/{id}`, `/api/jobs/{id}/stop`, `/api/jobs/{id}/heartbeat`, `/api/jobs/{id}/logs`, `/api/jobs/{id}/logs/stream` (SSE), `/api/jobs/{id}/artifacts`, `/api/jobs/{id}/eval`
- `compute.py`: `/api/overview`, `/api/compute/quota`, `/api/compute/colab/stop-all`, `/api/compute/kaggle/logs`, `/api/diag/speedtest/{upload,download,storage}`
- `datasets.py`: `/api/datasets`, `/api/datasets/{name}` (layered-batch manifest + SSD cache status)
- `mlflow_proxy.py`: `/api/mlflow/models` (server-side MLflow REST proxy using user's stored MLflow creds)
- `admin.py`: `/api/admin/overview`, `/api/admin/users/{id}/role`, `/api/admin/users/{id}/sessions`, `/api/admin/tokens`, `/api/admin/telegram/test`, `/api/admin/maintenance/run`
- `notifications.py`: `/api/notifications/{status,test}`, `/api/notifications/telegram/{status,test}`
