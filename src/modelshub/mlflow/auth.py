"""MLflow OIDC and Access Key authentication helpers, preflight checks, and smoke tests.

Supports:
1. ``mlflow-oidc-auth`` Access Key via HTTP Basic Auth
   (``MLFLOW_TRACKING_USERNAME`` + ``MLFLOW_TRACKING_PASSWORD``).
2. OAuth2 ``client_credentials`` grant with background JWT refresh
   (``MLFLOW_OIDC_TOKEN_URL``, ``MLFLOW_OIDC_CLIENT_ID``, ``MLFLOW_OIDC_CLIENT_SECRET``).
3. Static Bearer token (``MLFLOW_TRACKING_TOKEN``).
4. Preflight connectivity/auth verification catching 401/403 and HTML OIDC redirects.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MLFLOW_URI_ENV = "MLFLOW_TRACKING_URI"


class MLflowAuthError(RuntimeError):
    """Raised when MLflow authentication or preflight verification fails."""


def load_dotenv_file(env_path: str | Path | None = None) -> dict[str, str]:
    """Load KEY=VALUE pairs from a ``.env`` file without overwriting existing env vars."""
    path = Path(env_path) if env_path else (Path.cwd() / ".env")
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded

    try:
        with open(path, encoding="utf-8") as fp:
            for raw_line in fp:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export ") :].strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
                    loaded[key] = value
    except OSError as exc:
        logger.warning("Could not read .env file at %s: %s", path, exc)
    return loaded


def is_remote_tracking_uri(tracking_uri: str | None) -> bool:
    """Return True when the tracking URI targets an HTTP(S) MLflow server."""
    if not tracking_uri:
        return False
    return tracking_uri.strip().lower().startswith(("http://", "https://"))


def fetch_oidc_client_credentials_token(
    token_url: str,
    client_id: str,
    client_secret: str,
    scope: str | None = None,
    audience: str | None = None,
    timeout: float = 15.0,
) -> tuple[str, int]:
    """Fetch an access token via OAuth2 client_credentials grant."""
    payload: dict[str, str] = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if scope:
        payload["scope"] = scope
    if audience:
        payload["audience"] = audience

    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        token_url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        raise MLflowAuthError(
            f"OIDC token endpoint returned HTTP {exc.code}: {err_body}"
        ) from exc
    except Exception as exc:
        raise MLflowAuthError(f"Failed to fetch OIDC token from {token_url}: {exc}") from exc

    token = data.get("access_token")
    if not token:
        raise MLflowAuthError(
            f"OIDC token response missing 'access_token' (keys: {list(data.keys())})"
        )
    expires_in = int(data.get("expires_in", 3600))
    return str(token), max(60, expires_in)


class OIDCTokenRefresher:
    """Background daemon that refreshes an OIDC client_credentials JWT before expiry."""

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str | None = None,
        audience: str | None = None,
        refresh_fraction: float = 0.75,
    ) -> None:
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.scope = scope
        self.audience = audience
        self.refresh_fraction = max(0.1, min(0.95, refresh_fraction))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_expires_in = 3600

    def refresh_once(self) -> int:
        token, expires_in = fetch_oidc_client_credentials_token(
            token_url=self.token_url,
            client_id=self.client_id,
            client_secret=self.client_secret,
            scope=self.scope,
            audience=self.audience,
        )
        os.environ.pop("MLFLOW_TRACKING_USERNAME", None)
        os.environ.pop("MLFLOW_TRACKING_PASSWORD", None)
        os.environ["MLFLOW_TRACKING_TOKEN"] = token
        self._last_expires_in = expires_in
        logger.info("Acquired MLflow OIDC bearer token (expires in %ds).", expires_in)
        return expires_in

    def start(self) -> None:
        self.refresh_once()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="mlflow-oidc-token-refresher",
            daemon=True,
        )
        self._thread.start()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            wait_seconds = max(30.0, self._last_expires_in * self.refresh_fraction)
            if self._stop_event.wait(timeout=wait_seconds):
                break
            try:
                self.refresh_once()
            except Exception as exc:
                logger.warning("Background OIDC token refresh failed: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None


def resolve_tracking_uri(
    configured_uri: str | None = None,
    *,
    allow_local: bool = False,
) -> str:
    """Resolve the remote MLflow tracking URI from argument or environment."""
    uri = (configured_uri or os.environ.get(DEFAULT_MLFLOW_URI_ENV) or "").strip()
    if not uri:
        raise MLflowAuthError(
            "MLFLOW_TRACKING_URI is not configured. Set MLFLOW_TRACKING_URI in .env or pass --uri."
        )
    if is_remote_tracking_uri(uri):
        return uri.rstrip("/")
    if allow_local or os.environ.get("MODELSHUB_ALLOW_LOCAL_MLFLOW") == "1":
        return uri
    raise MLflowAuthError(
        f"Local MLflow tracking URI '{uri}' is not allowed unless allow_local=True. "
        "Configure an http:// or https:// MLflow server URI."
    )


def configure_mlflow_auth(
    tracking_uri: str | None = None,
    auth_mode: str = "auto",
    env_file: str | Path | None = None,
    *,
    allow_local: bool = False,
) -> tuple[str, str, OIDCTokenRefresher | None]:
    """Configure MLflow tracking URI and authentication environment variables."""
    load_dotenv_file(env_file)
    resolved_uri = resolve_tracking_uri(tracking_uri, allow_local=allow_local)
    os.environ[DEFAULT_MLFLOW_URI_ENV] = resolved_uri

    if not is_remote_tracking_uri(resolved_uri):
        return resolved_uri, "none", None

    mode = (auth_mode or "auto").strip().lower()
    has_basic = bool(
        os.environ.get("MLFLOW_TRACKING_USERNAME")
        and os.environ.get("MLFLOW_TRACKING_PASSWORD")
    )
    has_oidc_cc = bool(
        os.environ.get("MLFLOW_OIDC_TOKEN_URL")
        and os.environ.get("MLFLOW_OIDC_CLIENT_ID")
        and os.environ.get("MLFLOW_OIDC_CLIENT_SECRET")
    )
    has_bearer = bool(os.environ.get("MLFLOW_TRACKING_TOKEN"))

    if mode == "auto":
        if has_basic:
            mode = "basic"
        elif has_oidc_cc:
            mode = "oidc_client_credentials"
        elif has_bearer:
            mode = "bearer"
        else:
            mode = "none"

    if mode == "basic":
        if not has_basic:
            raise MLflowAuthError(
                "MLflow auth_mode='basic' requires MLFLOW_TRACKING_USERNAME and MLFLOW_TRACKING_PASSWORD."
            )
        os.environ.pop("MLFLOW_TRACKING_TOKEN", None)
        return resolved_uri, "basic", None

    if mode == "oidc_client_credentials":
        if not has_oidc_cc:
            raise MLflowAuthError(
                "MLflow auth_mode='oidc_client_credentials' requires "
                "MLFLOW_OIDC_TOKEN_URL, MLFLOW_OIDC_CLIENT_ID, and MLFLOW_OIDC_CLIENT_SECRET."
            )
        refresher = OIDCTokenRefresher(
            token_url=os.environ["MLFLOW_OIDC_TOKEN_URL"],
            client_id=os.environ["MLFLOW_OIDC_CLIENT_ID"],
            client_secret=os.environ["MLFLOW_OIDC_CLIENT_SECRET"],
            scope=os.environ.get("MLFLOW_OIDC_SCOPE"),
            audience=os.environ.get("MLFLOW_OIDC_AUDIENCE"),
        )
        refresher.start()
        return resolved_uri, "oidc_client_credentials", refresher

    if mode == "bearer":
        if not has_bearer:
            raise MLflowAuthError("MLflow auth_mode='bearer' requires MLFLOW_TRACKING_TOKEN.")
        os.environ.pop("MLFLOW_TRACKING_USERNAME", None)
        os.environ.pop("MLFLOW_TRACKING_PASSWORD", None)
        return resolved_uri, "bearer", None

    if mode == "none":
        return resolved_uri, "none", None

    raise MLflowAuthError(
        f"Unsupported MLflow auth_mode='{auth_mode}'. "
        "Valid options: 'auto', 'basic', 'oidc_client_credentials', 'bearer', 'none'."
    )


def _build_auth_headers() -> dict[str, str]:
    headers: dict[str, str] = {"Accept": "application/json"}
    username = os.environ.get("MLFLOW_TRACKING_USERNAME")
    password = os.environ.get("MLFLOW_TRACKING_PASSWORD")
    token = os.environ.get("MLFLOW_TRACKING_TOKEN")

    if username and password:
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def verify_mlflow_connection(
    tracking_uri: str,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Perform a lightweight preflight check catching 401/403 and HTML OIDC redirects."""
    if not is_remote_tracking_uri(tracking_uri):
        return {"ok": True, "uri": tracking_uri, "remote": False}

    base_uri = tracking_uri.rstrip("/")
    endpoint = f"{base_uri}/api/2.0/mlflow/experiments/search?max_results=1"
    req = urllib.request.Request(endpoint, headers=_build_auth_headers(), method="GET")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise MLflowAuthError(
                f"MLflow authentication rejected (HTTP {exc.code}) at {base_uri}. "
                "Verify MLFLOW_TRACKING_USERNAME / MLFLOW_TRACKING_PASSWORD or MLFLOW_TRACKING_TOKEN."
            ) from exc
        raise MLflowAuthError(
            f"MLflow server at {base_uri} returned HTTP {exc.code}: {exc.reason}"
        ) from exc
    except Exception as exc:
        raise MLflowAuthError(f"Could not reach MLflow server at {base_uri}: {exc}") from exc

    if (
        "text/html" in content_type
        or body.lstrip().startswith("<!DOCTYPE")
        or body.lstrip().startswith("<html")
    ):
        raise MLflowAuthError(
            f"MLflow server at {base_uri} returned an HTML page (likely an OIDC login redirect) "
            "instead of JSON. Configure MLFLOW_TRACKING_USERNAME and MLFLOW_TRACKING_PASSWORD."
        )

    try:
        parsed = json.loads(body) if body.strip() else {}
    except json.JSONDecodeError as exc:
        raise MLflowAuthError(
            f"MLflow server at {base_uri} returned invalid JSON (HTTP {status}): {body[:200]}"
        ) from exc

    experiments = parsed.get("experiments", []) if isinstance(parsed, dict) else []
    return {
        "ok": True,
        "uri": base_uri,
        "remote": True,
        "experiments_sampled": len(experiments),
    }


def run_mlflow_smoke_test(
    tracking_uri: str,
    experiment_name: str = "ModelsHub-SmokeTest",
) -> dict[str, Any]:
    """Execute a 2-step synthetic MLflow run to verify write and artifact permissions."""
    import mlflow

    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_experiment(experiment_name)

    with mlflow.start_run(run_name="modelshub-smoke-test") as run:
        mlflow.set_tags({"test.type": "smoke_test", "source": "modelshub"})
        mlflow.log_params({"smoke.epochs": "2", "smoke.model": "synthetic"})
        mlflow.log_metrics({"loss/train_loss": 0.95, "metrics/val_score": 0.42}, step=1)
        mlflow.log_metrics({"loss/train_loss": 0.61, "metrics/val_score": 0.68}, step=2)

        with tempfile.TemporaryDirectory(prefix="mlflow_smoke_") as tmp_dir:
            artifact_file = Path(tmp_dir) / "smoke_check.txt"
            artifact_file.write_text("ModelsHub MLflow smoke test OK\n", encoding="utf-8")
            mlflow.log_artifact(str(artifact_file), artifact_path="smoke")

        run_id = str(run.info.run_id)
        exp_id = str(run.info.experiment_id)

    run_url = (
        f"{tracking_uri.rstrip('/')}/#/experiments/{exp_id}/runs/{run_id}"
        if is_remote_tracking_uri(tracking_uri)
        else None
    )
    logger.info("MLflow smoke test succeeded (run_id=%s).", run_id)
    return {
        "ok": True,
        "experiment": experiment_name,
        "run_id": run_id,
        "run_url": run_url,
    }
