# Migrating `DeepLearningProject` (`algae-dynamics`) to `ModelsHub`

Execute these steps **after** `ModelsHub` is verified locally and behind your server reverse proxy:

1. **Deploy `ModelsHub` Stack for Algae Dynamics:**
   - Copy `deploy/docker-compose.hub-only.yml` (or `deploy/docker-compose.yml` if self-hosting MLflow together) and `.env.example` → `.env`.
   - Set `HUB_PROJECT_NAME=Algae Dynamics Hub`, `DEFAULT_ENTRYPOINT=algae_dynamics.train`, `HUB_LEADERBOARD_METRICS=val_loss,light_mse,light_corr,r_ext_mae`, `REPO_URL=https://github.com/bytestrick/algae-dynamics.git`, and your existing Authentik OIDC + Aruba FTP + Public URL + Telegram settings.
   - Reuse your existing `HUB_ENCRYPTION_KEY`, `HUB_JWT_SECRET`, and `./data/hub.db` (ModelsHub runs additive SQLite migrations automatically on startup!).
2. **Update `DeepLearningProject/pyproject.toml`:**
   - Add `"modelshub @ git+https://github.com/Wip-Sama/ModelsHub.git@v0.1.0"` to `dependencies` (or dev group).
   - Teammates switch from `uv run --project hub algae-hub ...` to `uv run modelshub ...`.
3. **Retire duplicated code:**
   - Remove `DeepLearningProject/hub/` once end-to-end Kaggle/Colab + Web UI + eval chart smoke tests pass.
