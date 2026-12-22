# Frontend Subsystem Context

Covers `frontend/` (React 19 + TypeScript + Vite 6 + Tailwind CSS 4 + Recharts + Lucide icons).

## Architecture & Conventions

- **Project-Agnostic UI:** Never hardcode project names, repo URLs, or domain-specific metric names in components. Read branding and defaults from `GET /api/auth/config` (`project_name`, `mlflow_tracking_uri`, `leaderboard_metrics`, `default_entrypoint`, `default_branch`).
- **Dynamic Leaderboard & Charts (`WorkbenchLayout.tsx`, `LossChart.tsx`):**
  - Leaderboard columns derive from `authConfig.leaderboard_metrics` plus any numeric keys discovered in `summary_metrics`.
  - `LossChart` plots generic epoch history (`train_loss`, `val_loss`, or primary metric).
  - Optional domain evaluation panels (e.g., `TimeSeriesEvalChart` when `eval_predictions.json` contains `simulations` with `time`/`true_A`/`pred_A`) render **only** when matching eval data is present.
- **API Client (`src/api/client.ts`):** Uses `credentials: 'same-origin'` with cookie-based auth; all errors throw `Error` with `HTTP <status>: <detail>`.
- **Dev & Build:**
  - `npm --prefix frontend run dev` proxies `/api`, `/auth`, `/health` to `http://127.0.0.1:8080`.
  - `npm --prefix frontend run build` runs `tsc -b && vite build` outputting to `frontend/dist` (copied into `/app/static` in `deploy/Dockerfile`).
