# ModelsHub — Root Agent Context

**ModelsHub** is a project-agnostic, self-hosted ML Experiment, Storage & Compute Hub. It unifies:
- **Multi-user Auth & Encrypted Vault:** Authentik OIDC (PKCE + Device Flow), RBAC (`admin`/`member`), revocable PATs (`mhub_pat_...`), internal `HUB_SERVICE_TOKEN` (for MLflow container → Hub traffic), ephemeral job-scoped HS256 JWTs, and Fernet-encrypted per-user credentials (Kaggle 2-slot, Colab ADC, MLflow Access Key, GitHub PAT).
- **Generic FTPS / Aruba Storage Bridge:** Zero-disk RAM-pipe uploads, resumable adaptive HTTP Range downloads (`16→2 MiB`), optional direct Public HTTPS reads (SHA-256 verified + Hub fallback), SSD `ArchiveCache`, and `.htaccess` folder init.
- **Datasets, Packs & Models:** Both SQLite-registered immutable Packs/Splits (`feature_pack`, `split`, `dataset`) AND layered-batch versioned `DatasetRegistry` (`manifest.json` + incremental `batches/*.tar.gz` + `/kaggle/input` & Google Drive mirrors + `publish-kaggle`), plus MLflow/Storage `model pull`.
- **Integrated MLflow Stack:** Optional `postgres` + `mlflow` (`mlflow-oidc-auth`) with `ModelsHubArtifactRepository` (`modelshub://`, `aruba://`, and legacy `womodels://` schemes — zero permanent server disk).
- **Compute & Telemetry:** Per-user isolated Kaggle & Google Colab orchestration, 12h single-use bootstrap tickets, 30s runner heartbeats, SSE log streaming, cooperative/hard job stop, and Telegram Bot alerts.
- **Web UI & CLI:** Generic React 19 + TypeScript + Vite + Tailwind 4 + Recharts SPA and unified `modelshub` Typer CLI.

---

## Repository Map & Subsystem Contexts

Read only the subsystem `CONTEXT.md` relevant to your task:

| Path | Responsibility | Deeper Context |
| :--- | :--- | :--- |
| `src/modelshub/storage/` | `StorageBackend` ABC, `FTPStorageBackend` (`ArubaFTPBackend`), `S3StorageBackend` (S3/R2/MinIO), `HubHTTPSBackend`, `LocalDirBackend`, `_QueueStreamReader`, LRU `ArchiveCache` | [storage/CONTEXT.md](src/modelshub/storage/CONTEXT.md) |
| `src/modelshub/datasets/` | Layered-batch versioned `DatasetRegistry` (`init`, `add-batch`, `replace-batch`, `materialize_dataset`, `upload_staged_snapshot`) | [storage/CONTEXT.md](src/modelshub/storage/CONTEXT.md) |
| `src/modelshub/mlflow/` | `ModelsHubArtifactRepository` plugin, `mlflow_auth` (Basic/Bearer/OIDC CC refresher/preflight), generic `model_puller` | [storage/CONTEXT.md](src/modelshub/storage/CONTEXT.md) |
| `src/modelshub/server/` | FastAPI app factory, `HubSettings`, SQLite WAL DB, Auth/OIDC/Vault, Kaggle/Colab dispatchers, `JobManager`, Telegram notifier, API routers | [server/CONTEXT.md](src/modelshub/server/CONTEXT.md) |
| `src/modelshub/runner/` | Unified cloud VM runner (`run_experiment.py`) supporting Standard Contract mode & Layered-Batch Dataset mode | [docs/EXPERIMENT_CONTRACT.md](docs/EXPERIMENT_CONTRACT.md) |
| `src/modelshub/cli/` | Unified `modelshub` Typer CLI & `HubClient` (`~/.config/modelshub/credentials.json` + `.env` fallback) | [docs/CLI_REFERENCE.md](docs/CLI_REFERENCE.md) |
| `frontend/` | React 19 + TS + Vite + Tailwind 4 + Recharts SPA served at `/` | [frontend/CONTEXT.md](frontend/CONTEXT.md) |
| `deploy/` | Multi-stage `Dockerfile`, `Dockerfile.mlflow`, `docker-compose.yml`, `docker-compose.hub-only.yml`, `.env.example`, `nginx.conf.example` | [deploy/CONTEXT.md](deploy/CONTEXT.md) |
| `docs/` | Human setup guide (all keys/tokens), experiment contract, storage/MLflow guide, migration checklists | [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md) |

---

## Global Invariants (MUST PRESERVE)

1. **Python >=3.10 Compatibility:** Always use `from __future__ import annotations` and Python 3.10-compatible stdlib/typing so `WOModels` (`>=3.10,<3.13`), `DeepLearningProject` (`>=3.12`), and Kaggle/Colab VMs install `modelshub` cleanly.
2. **Package Dependency Split:** Default `modelshub` install MUST stay lightweight (`httpx`, `typer`, `rich`, `pyyaml` only — no FastAPI/Uvicorn/cryptography/mlflow imports at top-level of client/storage/runner modules). Server dependencies belong strictly under `modelshub.server` (`modelshub[server]`).
3. **Explicit Top-Level Imports:** Avoid wildcard (`*`) imports. Keep imports explicit and top-level (only guard truly optional runtime deps like `mlflow` or `rich` when needed).
4. **Security & Secret Hygiene:**
   - Never return decrypted credentials, PAT hashes, or raw tokens in any API response (except the one-time plaintext PAT creation response and single-use bootstrap ticket redemption).
   - Register all server & user secrets in `SecretRedactor` and scrub all job logs before writing/reading.
   - Job-scoped JWTs (`HUB_JOB_TOKEN`) may only write under `<STORAGE_RUNS_PREFIX>/<job_id>/` and `<STORAGE_CHECKPOINTS_PREFIX>/<job_id>/` and post heartbeats/logs/artifacts for their own `job_id`.
   - `HUB_SERVICE_TOKEN` is scoped strictly to `read` + `storage:write` (never `admin` or `jobs:write`).
5. **Backward-Compatible Env & URI Aliases:**
   - Support both generic `FTP_*` / `STORAGE_PUBLIC_BASE_URL` and legacy `ARUBA_FTP_*` / `ARUBA_PUBLIC_BASE_URL`.
   - Register `modelshub://`, `aruba://`, and `womodels://` in MLflow artifact repository entry points.
6. **Logging & Tests:** Log informative messages in English. Run `uv run ruff check src tests` and `uv run pytest -v` (and `npm --prefix frontend run build` for UI changes) before finishing any change.

---

## Quick Verification Commands

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -v
npm --prefix frontend run build
docker compose -f deploy/docker-compose.yml config
```
