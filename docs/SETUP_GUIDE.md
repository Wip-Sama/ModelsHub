# ModelsHub — Complete Setup & Key Acquisition Guide

This guide walks through deploying **ModelsHub** (with optional integrated **MLflow + Postgres**) behind a TLS reverse proxy, and shows **exactly where to obtain or generate every key, token, and credential**.

---

## 1. Quick Deployment Overview

Each ML project gets its own isolated Docker Compose stack using the same public **ModelsHub** Docker images:

```bash
# On your server:
mkdir -p /opt/modelshub-<project> && cd /opt/modelshub-<project>
# Copy deploy/docker-compose.yml (or docker-compose.hub-only.yml) and deploy/.env.example -> .env
cp deploy/.env.example .env
# Edit .env with the keys from Section 2 below
docker compose up -d
```

- **Persistent host directories:**
  - `./data` → `/data` (SQLite WAL DB `hub.db`, per-user isolated `users/`, SSD `cache/`, redacted `logs/`)
  - `./pgdata` → Postgres data (MLflow experiments, runs, metrics, Model Registry)
  - `./mlflow-auth` → `mlflow-oidc-auth` SQLite DB (users & personal MLflow Access Keys)

---

## 2. Where to Obtain Every Key & Secret

### 2.1 Core Hub Secrets (Generated Locally)

Run these commands on any machine with Python / OpenSSL:

```bash
# 1. HUB_ENCRYPTION_KEY (Fernet 32-byte URL-safe base64 key — encrypts all per-user credentials)
#    CRITICAL: Back this up safely! Losing it means users must re-enter their stored credentials.
python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'

# 2. HUB_JWT_SECRET (HS256 signing key for short-lived job-scoped runner JWTs)
openssl rand -hex 32

# 3. HUB_SERVICE_TOKEN (Internal machine token for MLflow container -> Hub artifact streaming)
openssl rand -hex 32

# 4. POSTGRES_PASSWORD & MLFLOW_OIDC_SECRET_KEY (if running integrated MLflow)
openssl rand -hex 24
openssl rand -hex 32
```

### 2.2 Authentik OIDC (Web UI SSO + CLI Login & Optional Device Code Flow)

1. Open your **Authentik Admin Interface** → **Applications → Providers → Create → OAuth2/OpenID Provider**:
   - **Name:** `ModelsHub (<Project>)`
   - **Client type:** `Confidential`
   - **Redirect URIs / Origins:** `strict: https://hub.<your-domain>/auth/callback`
   - **Scopes:** Select `openid`, `email`, `profile`, and a Scope Mapping that includes `groups` (or `roles`).
   - Save and copy:
     - **Client ID** → `OIDC_CLIENT_ID` (or `HUB_OIDC_CLIENT_ID` when sharing `.env` with MLflow)
     - **Client Secret** → `OIDC_CLIENT_SECRET` (or `HUB_OIDC_CLIENT_SECRET`)
2. Go to **Applications → Applications → Create** and bind it to the provider (e.g. slug `modelshub-project`).
   - Copy the **OpenID Configuration Issuer** URL (e.g. `https://auth.<your-domain>/application/o/modelshub-project/`) → `OIDC_ISSUER_URL`.
3. Create/assign Authentik Groups (e.g. `<project>-admins` and `<project>-users`):
   - `OIDC_ADMIN_GROUPS=<project>-admins,authentik Admins`
   - `OIDC_ALLOWED_GROUPS=<project>-users,<project>-admins`
   - `OIDC_REQUIRE_ROLE=true`
4. **CLI Login (`modelshub auth login`):**
   - **Default (Zero Extra Authentik Config):** `modelshub auth login --hub-url https://hub.<your-domain>` uses **Hub Browser Handoff** (`/auth/cli?code=...`), which reuses your standard Authentik Web OIDC login and mints a 90-day PAT when you click **Approve CLI Login**.
   - **Optional — Direct Authentik RFC 8628 Device Flow (`modelshub auth login --device`):**
     If you want `https://auth.<your-domain>/device?code=...` to work directly (otherwise Authentik returns `404` on `/device`):
     1. In Authentik Admin → **Flows & Stages → Stages → Create → OAuth Device Code Stage** (name it e.g. `default-oauth-device-code-stage`).
     2. Go to **Flows & Stages → Flows → Create**:
        - **Name:** `Device Code Flow`, **Slug:** `device-code-flow`, **Designation:** `Stage configuration` (or `Authentication` on older Authentik versions).
        - Open the new flow → **Stage Bindings → Bind existing stage** → bind `default-oauth-device-code-stage` (order `10`).
     3. Go to **System → Brands → Edit (`authentik-default`) → Default Flows → Device code flow** → select your `Device Code Flow` and save.
     4. Test with `modelshub auth login --hub-url https://hub.<your-domain> --device`.
5. **If running integrated MLflow:** Create a second OAuth2/OpenID Provider in Authentik for MLflow with redirect URI `https://mlflow.<your-domain>/callback`, and fill `OIDC_DISCOVERY_URL`, `MLFLOW_OIDC_CLIENT_ID`, `MLFLOW_OIDC_CLIENT_SECRET`, `MLFLOW_OIDC_REDIRECT_URI` in `.env`.

### 2.3 Generic FTP / FTPS Storage (e.g. Aruba Hosting) & MLflow Caching

1. From your hosting provider's control panel (e.g. Aruba Hosting → **FTP Access**):
   - **Host:** `ftp.yourdomain.ext` → `FTP_HOST` (or `ARUBA_FTP_HOST`)
   - **Port:** `21` → `FTP_PORT`
   - **Username / Password:** → `FTP_USER` / `FTP_PASS` (kept strictly server-side, never sent to Kaggle/Colab VMs)
   - **Base Directory:** Existing writable folder on the FTP server (e.g. `/www.yourdomain.ext/modelshub-project`) → `FTP_BASE_DIR`
   - **TLS:** `true` → `FTP_TLS` (explicit FTPS with `PROT P` and passive mode)
2. **MLflow Artifact Caching & FTPS Connection Pooling:**
   - `HUB_CACHE_MAX_GB=5` — LRU cap for the Hub SSD cache (`/data/cache`), storing dataset/pack archives and small MLflow artifacts (plots, YAML, JSON, CSV, logs).
   - `HUB_ARTIFACT_CACHE_MAX_FILE_MB=25` — Maximum individual MLflow artifact size cached on SSD; larger files (`.pt`, `.onnx`, `.safetensors`, checkpoints) remain 100% zero-disk streamed.
   - `HUB_META_CACHE_TTL_SEC=45` — In-memory write-through TTL cache for FTP directory listings and file sizes (invalidated immediately on upload/delete).
3. **Optional — Direct Public HTTPS Reads (Recommended for Fast Cloud Downloads):**
   - If your FTP directory is served over HTTPS by your web host (e.g. `https://files.yourdomain.ext/modelshub-project`), set `STORAGE_PUBLIC_BASE_URL` (or `ARUBA_PUBLIC_BASE_URL`).
   - Cloud VMs and CLI downloads will fetch directly over HTTPS with SHA-256 verification and automatically fall back to the Hub HTTPS bridge if unavailable.
   - After starting the Hub, run **`modelshub init-storage`** (or click **Init Folders + .htaccess** in the Admin Console) to create default folders and upload `.htaccess` (`Options -Indexes`) so directory listings are disabled.

### 2.4 GitHub Fine-Grained Read-Only PAT (For Cloning Private ML Repos)

1. Go to **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. **Resource owner:** Your user or org owning the ML repo.
3. **Repository access:** Select **Only select repositories** → pick the target ML repo.
4. **Repository permissions:** Set **Contents → Read-only** (leave everything else as No access).
5. Copy the `github_pat_...` token → `GITHUB_TOKEN` in `.env` (teammates can also set personal overrides in the Web UI Credentials tab).

### 2.5 Kaggle API Token (Per-User in Vault, or Server Fallback)

1. Go to **Kaggle → Settings → API** → **Generate New Token** (modern tokens start with `KGAT_...`; legacy `kaggle.json` keys are also supported).
2. Copy your **Kaggle username** and **`KGAT_...` token**.
3. Each user stores their own credentials via:
   - **Web UI:** Credentials tab → **Kaggle Account → Add / Rotate** → click **Test**.
   - **CLI:** `modelshub creds set-kaggle` then `modelshub creds test kaggle`.
4. *(Optional solo fallback)* You may also set `KAGGLE_USERNAME` + `KAGGLE_API_TOKEN` in `.env`.

### 2.6 Google Colab ADC Credentials (Per-User, Optional)

`google-colab-cli --auth adc` requires **four specific OAuth scopes**:

1. Install **Google Cloud CLI (`gcloud`)**:
   - Windows: `winget install Google.CloudSDK`
   - macOS: `brew install --cask google-cloud-sdk`
   - Linux: https://cloud.google.com/sdk/docs/install
2. Mint Application Default Credentials with all 4 scopes (sign in with the Google account that has Colab / Colab Pro):
   - **Windows PowerShell:**
     ```powershell
     gcloud auth application-default login --scopes="openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory"
     ```
   - **Linux / macOS Bash:**
     ```bash
     gcloud auth application-default login \
       --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory
     ```
3. Upload encrypted to ModelsHub:
   - **CLI:** `modelshub creds link-colab` (auto-reads `%APPDATA%\gcloud\application_default_credentials.json` or `~/.config/gcloud/application_default_credentials.json`).
   - **Web UI:** Paste the JSON contents into **Credentials → Google Colab ADC**.
4. Verify: `modelshub creds test colab` (or click **Test** in the Web UI).

### 2.7 MLflow OIDC Access Key (Per-User)

1. Open your MLflow UI (`https://mlflow.<your-domain>`) and sign in with Authentik.
2. Open your user profile / **Access Keys** page and generate a personal Access Key.
3. Store in ModelsHub:
   - **CLI:** `modelshub creds set-mlflow` (username/email + Access Key).
   - **Web UI:** Credentials tab → **MLflow OIDC Access Key → Add / Rotate**.

### 2.8 Telegram Bot Notifications (Optional)

1. Message **`@BotFather`** on Telegram → `/newbot` → copy the token (`123456789:AA...`) → `TELEGRAM_BOT_TOKEN`.
2. Open your new bot in Telegram and click **Start** (and/or add it to a team group).
3. Send a message to the bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and read `message.chat.id` (group IDs start with `-100...`).
4. Set `TELEGRAM_DEFAULT_CHAT_ID` in `.env` for a shared team channel, and/or let each user save their personal chat ID in **Credentials → Telegram Notifications** (or `modelshub notify set-chat <CHAT_ID>`).

---

## 3. Reverse Proxy Setup (Nginx / `nginx-ui`)

Use [deploy/nginx.conf.example](../deploy/nginx.conf.example) for both `hub.<your-domain>` and `mlflow.<your-domain>`. Critical directives:

- `client_max_body_size 4G;` (prevents HTTP `413` on multi-GB dataset/checkpoint uploads)
- `proxy_request_buffering off;` and `proxy_buffering off;` (enables zero-disk streaming and unbuffered SSE logs)
- `proxy_http_version 1.1;` and `proxy_set_header Connection "";` (keeps SSE connections alive)
- `proxy_set_header Host $host;` and `proxy_set_header X-Forwarded-Proto $scheme;` (ensures HTTPS OIDC callbacks)
- `proxy_read_timeout 600s;` and `proxy_send_timeout 600s;`

---

## 4. First-Run Verification Checklist

```bash
# 1. Authenticate CLI via Authentik Device Flow
modelshub auth login --hub-url https://hub.<your-domain>

# 2. Verify Hub health, auth, and FTP write/read/delete permissions
modelshub doctor

# 3. Initialize default remote folders + .htaccess (admin only)
modelshub init-storage

# 4. Run throughput benchmark (PC <-> Hub and Hub <-> FTP)
modelshub speedtest

# 5. Verify MLflow auth & zero-disk artifact logging
modelshub mlflow-check --smoke-test
```
