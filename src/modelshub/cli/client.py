"""CLI HTTP client and local credential configuration loader for ``modelshub``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from modelshub.mlflow.auth import load_dotenv_file


def default_config_path() -> Path:
    """Return ``~/.config/modelshub/credentials.json`` (or ``MODELSHUB_CONFIG_PATH`` override)."""
    override = os.environ.get("MODELSHUB_CONFIG_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "modelshub" / "credentials.json"


def save_cli_config(hub_url: str, token: str, config_path: Path | None = None) -> Path:
    """Persist ``hub_url`` and PAT ``token`` with ``0600`` permissions."""
    path = config_path or default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"hub_url": hub_url.strip().rstrip("/"), "token": token.strip()}
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return path


def load_cli_config(config_path: Path | None = None) -> tuple[str, str]:
    """Load ``(hub_url, token)`` prioritizing explicit ``HUB_TOKEN``, saved personal PAT, then service tokens."""
    load_dotenv_file()
    env_url = os.environ.get("HUB_URL", "").strip().rstrip("/")
    explicit_tok = os.environ.get("HUB_TOKEN", "").strip()
    service_or_legacy_tok = (
        os.environ.get("HUB_API_TOKEN")
        or os.environ.get("HUB_SERVICE_TOKEN")
        or ""
    ).strip()

    file_url = ""
    file_tok = ""
    path = config_path or default_config_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            file_url = str(data.get("hub_url") or "").strip().rstrip("/")
            file_tok = str(data.get("token") or "").strip()
        except (OSError, json.JSONDecodeError):
            pass

    hub_url = env_url or file_url
    # Prefer explicit HUB_TOKEN, then saved personal PAT (mhub_pat_...) from `modelshub auth login`,
    # falling back to HUB_API_TOKEN / HUB_SERVICE_TOKEN for headless/service usage.
    if explicit_tok:
        token = explicit_tok
    elif file_tok.startswith("mhub_pat_"):
        token = file_tok
    else:
        token = service_or_legacy_tok or file_tok
    if not hub_url:
        raise RuntimeError(
            "ModelsHub URL is not configured. Run `modelshub auth login --hub-url https://...` "
            "or set HUB_URL in your environment/.env."
        )
    return hub_url, token


class HubClient:
    """Thin authenticated httpx wrapper for talking to ModelsHub REST endpoints."""

    def __init__(
        self,
        hub_url: str | None = None,
        token: str | None = None,
        timeout: float = 60.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if hub_url is None:
            loaded_url, loaded_tok = load_cli_config()
            self.hub_url = loaded_url.rstrip("/")
            self.token = loaded_tok if token is None else token
        else:
            self.hub_url = hub_url.strip().rstrip("/")
            self.token = token or ""
        self.timeout = timeout
        self._client = http_client

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        url = f"{self.hub_url}{path}"
        close_client = self._client is None
        client = self._client if self._client is not None else httpx.Client(timeout=self.timeout)
        try:
            resp = client.request(
                method,
                url,
                json=json_body,
                params=clean_params or None,
                headers=self._headers(),
            )
            if resp.status_code >= 400:
                detail = resp.text[:400]
                try:
                    parsed = resp.json()
                    if isinstance(parsed, dict) and "detail" in parsed:
                        detail = str(parsed["detail"])
                except ValueError:
                    pass
                raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
            if not resp.content:
                return {}
            return resp.json()
        finally:
            if close_client:
                client.close()
