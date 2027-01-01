# ModelsHub

Project-agnostic, self-hosted **ML Experiment, Storage & Compute Hub** with integrated **MLflow + Postgres**, generic **FTPS / Aruba storage bridge**, **Kaggle & Google Colab orchestration**, **Authentik OIDC**, **Telegram alerts**, unified **CLI**, and **React Web UI**.

## Key Features
- **Project-Agnostic Stacks:** Deploy one isolated stack per ML project using the same public GHCR Docker images (`ghcr.io/wip-sama/modelshub` and `ghcr.io/wip-sama/modelshub-mlflow`), configured purely via `.env`.
- **4-Tier Security & Per-User Vault:** Authentik OIDC (PKCE + Device Flow), revocable PATs (`mhub_pat_...`), internal `HUB_SERVICE_TOKEN` (for zero-disk MLflow → Hub streaming), job-scoped HS256 JWTs, and Fernet-encrypted per-user credentials (isolated 2-slot Kaggle, Colab ADC, MLflow Access Key, GitHub PAT).
- **Generic FTPS / Aruba Storage Bridge:** Zero-disk RAM-pipe uploads, resumable adaptive HTTP Range downloads (`16→2 MiB`), optional direct Public HTTPS reads (SHA-256 verified + Hub fallback), SSD `ArchiveCache`, and `.htaccess` initialization.
- **Datasets, Packs & Model Pulling:** Both layered-batch versioned datasets (`modelshub dataset ...` with `/kaggle/input` & Drive hybrid mirrors) and SQLite immutable packs/splits (`modelshub pack ...`), plus `modelshub model pull`.
- **Integrated MLflow Artifact Plugin:** Registers `modelshub://`, `aruba://`, and legacy `womodels://` artifact URIs with zero permanent server disk usage.
- **Web UI & CLI:** Generic React 19 + TypeScript + Tailwind 4 + Recharts workbench (dynamic leaderboard metrics, optional eval chart schemas, Admin Console, Credentials Vault, Telegram preferences) and `modelshub` Typer CLI.

## Documentation
- **AI Agents & Contributors:** Start with [CONTEXT.md](CONTEXT.md) (and subsystem `CONTEXT.md` files under `src/modelshub/storage/`, `src/modelshub/server/`, `frontend/`, `deploy/`).
- **Complete Setup & Every Key/Token:** [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)
- **Experiment Runner Contract:** [docs/EXPERIMENT_CONTRACT.md](docs/EXPERIMENT_CONTRACT.md)
- **Migrating Existing Projects:** [docs/MIGRATION_WOMODELS.md](docs/MIGRATION_WOMODELS.md) · [docs/MIGRATION_ALGAE.md](docs/MIGRATION_ALGAE.md)
- **Algae Dynamics on Kaggle:** [docs/KAGGLE_ALGAE_DYNAMICS.md](docs/KAGGLE_ALGAE_DYNAMICS.md)

## Quick Start (Client / ML Repo)

```bash
# Add lightweight client + CLI + runner + MLflow plugin to any Python >=3.10 repo
uv add "modelshub @ git+https://github.com/Wip-Sama/ModelsHub.git"

# Authenticate via Authentik Device Flow
uv run modelshub auth login --hub-url https://hub.example.com
uv run modelshub doctor
```

## Local Development & Tests

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -v
npm --prefix frontend install && npm --prefix frontend run build
```
