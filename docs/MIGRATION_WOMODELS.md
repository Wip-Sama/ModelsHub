# Migrating `WOModels` to `ModelsHub`

Execute these steps **after** `ModelsHub` is verified locally and behind your server reverse proxy:

1. **Deploy `ModelsHub` Stack for WOModels:**
   - Copy `deploy/docker-compose.yml` and `deploy/.env.example` → `.env` on the server.
   - Set `HUB_PROJECT_NAME=WOModels Hub`, `REPO_URL=https://github.com/WindsOf/WOModels.git`, `FTP_BASE_DIR` matching your existing `ARUBA_FTP_BASE_DIR`, `MLFLOW_ARTIFACT_SCHEME=womodels` (or `modelshub` — both plus `aruba://` are registered so existing Postgres runs remain readable!).
   - Point `MLFLOW_PGDATA_DIR` to your existing `pgdata` directory and `MLFLOW_LEGACY_ARTIFACTS_DIR` to legacy `mlartifacts`.
   - Set `HUB_SERVICE_TOKEN` so MLflow streams artifacts to ModelsHub over internal Docker DNS.
2. **Update `WOModels/pyproject.toml`:**
   - Add `"modelshub @ git+https://github.com/Wip-Sama/ModelsHub.git@v0.1.0"` to `dependencies`.
   - Remove `[project.entry-points."mlflow.artifact_repository"]` (now provided by `modelshub`).
   - Optionally keep a thin `cloud` CLI shim or switch directly to `uv run modelshub ...`.
3. **Update `WOModels/detection/utils/mlflow_tracker.py`:**
   - Replace `from cloud.mlflow_aruba_plugin import register_womodels_artifact_repository` with `from modelshub.mlflow.artifact_plugin import register_modelshub_artifact_repository`.
4. **Retire duplicated code:**
   - Remove `WOModels/cloud/` and `WOModels/docker/{womodels-hub,mlflow-aruba-plugin}/` once smoke tests pass.
