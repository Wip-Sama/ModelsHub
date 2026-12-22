# Deploy & Reverse Proxy Context

Covers `deploy/` and `.github/workflows/`.

## Container Images

1. **`deploy/Dockerfile` → `ghcr.io/wip-sama/modelshub`:**
   - Stage 1 (`node:22-alpine`): builds `frontend/` into `/frontend/dist`.
   - Stage 2 (`python:3.12-slim`): installs `google-cloud-cli`, `modelshub[server]`, `kaggle`, `google-colab-cli`, copies `/app/static`, runs `uvicorn modelshub.server.app:get_asgi_app --factory --proxy-headers --forwarded-allow-ips "*"`.
2. **`deploy/Dockerfile.mlflow` → `ghcr.io/wip-sama/modelshub-mlflow`:**
   - Base `ghcr.io/mlflow/mlflow:latest-full` + `mlflow-oidc-auth` + lightweight `modelshub` package (registering `modelshub://`, `aruba://`, and `womodels://` artifact repositories).

## Compose Modes

- **All-in-One (`deploy/docker-compose.yml`):** `modelshub` + `postgres:16-alpine` + `mlflow`. MLflow talks to Hub over internal Docker DNS (`http://modelshub:8080`) using `HUB_SERVICE_TOKEN` so artifacts stream zero-disk to FTPS.
- **Hub-Only (`deploy/docker-compose.hub-only.yml`):** Runs only `modelshub` pointing at an external `MLFLOW_TRACKING_URI`.

## Reverse Proxy Requirements (`deploy/nginx.conf.example`)

Both Hub and MLflow run behind TLS reverse proxy (e.g., `nginx-ui`):
- `client_max_body_size 4G;` (or `0`) for multi-GB dataset/checkpoint uploads.
- `proxy_request_buffering off;` and `proxy_buffering off;` for zero-disk streaming & SSE logs (`/api/jobs/{id}/logs/stream`).
- `proxy_http_version 1.1;` + `proxy_set_header Connection "";` for SSE keep-alive.
- `proxy_set_header Host $host;` and `proxy_set_header X-Forwarded-Proto $scheme;` for valid HTTPS OIDC callbacks.
- `proxy_read_timeout 600s; proxy_send_timeout 600s;`.
