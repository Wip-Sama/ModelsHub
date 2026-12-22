"""Discord Embed and Generic JSON/HMAC Webhook notification senders."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

import httpx

from modelshub.server.db import utc_now_iso

logger = logging.getLogger(__name__)

DISCORD_EVENT_COLORS: dict[str, int] = {
    "submit": 0x38BDF8,    # sky
    "complete": 0x10B981,  # emerald
    "fail": 0xF43F5E,      # rose
    "stop": 0xF59E0B,      # amber
}

EVENT_TITLES: dict[str, str] = {
    "submit": "Job Submitted",
    "complete": "Job Completed",
    "fail": "Job Failed",
    "stop": "Job Stopped",
}


def compute_webhook_signature(secret: str, body_bytes: bytes) -> str:
    """Return ``sha256=<hex>`` HMAC signature for verifying generic webhook payloads."""
    mac = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


class DiscordWebhookNotifier:
    """Sends rich Discord Embed payloads to a Discord Webhook URL."""

    def __init__(
        self,
        *,
        project_name: str = "ModelsHub",
        default_webhook_url: str = "",
        hub_public_url: str = "",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.project_name = project_name.strip() or "ModelsHub"
        self.default_webhook_url = default_webhook_url.strip()
        self.hub_public_url = hub_public_url.strip().rstrip("/")
        self._client = http_client

    @property
    def configured(self) -> bool:
        return bool(self.default_webhook_url)

    def build_embed(self, event: str, job: dict[str, Any]) -> dict[str, Any]:
        title = f"{EVENT_TITLES.get(event, event.title())} · {self.project_name}"
        fields: list[dict[str, Any]] = [
            {"name": "Model", "value": f"`{job.get('model_family') or 'custom'}`", "inline": True},
            {"name": "Author", "value": str(job.get("author_name") or job.get("created_by") or "unknown"), "inline": True},
            {"name": "Compute", "value": f"{job.get('backend', '')} ({job.get('gpu', '')})", "inline": True},
            {"name": "Job ID", "value": f"`{job.get('job_id', '')}`", "inline": False},
        ]

        summary = job.get("summary_metrics") or {}
        metrics = summary.get("metrics") if isinstance(summary.get("metrics"), dict) else summary
        if isinstance(metrics, dict):
            bits = [
                f"{k}=`{v:.4f}`"
                for k, v in metrics.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            ][:4]
            if bits:
                fields.append({"name": "Metrics", "value": " · ".join(bits), "inline": False})

        if job.get("error") and event in ("fail", "stop"):
            fields.append({"name": "Detail", "value": str(job["error"])[:250], "inline": False})

        embed: dict[str, Any] = {
            "title": title,
            "color": DISCORD_EVENT_COLORS.get(event, 0x64748B),
            "fields": fields,
            "timestamp": utc_now_iso(),
        }
        if self.hub_public_url:
            embed["url"] = self.hub_public_url
        return {"embeds": [embed]}

    def send_payload(self, webhook_url: str, payload: dict[str, Any]) -> dict[str, Any]:
        target = webhook_url.strip()
        if not target:
            return {"ok": False, "error": "No Discord webhook URL provided or configured."}
        close_client = self._client is None
        client = self._client if self._client is not None else httpx.Client(timeout=10.0)
        try:
            resp = client.post(target, json=payload)
            if resp.status_code >= 400:
                return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:250]}"}
            return {"ok": True}
        except httpx.HTTPError as exc:
            logger.warning("Discord webhook error: %s", exc)
            return {"ok": False, "error": str(exc)}
        finally:
            if close_client:
                client.close()


class GenericWebhookNotifier:
    """Sends structured JSON job event webhooks with optional HMAC-SHA256 signing."""

    def __init__(
        self,
        *,
        project_name: str = "ModelsHub",
        default_webhook_url: str = "",
        webhook_secret: str = "",
        hub_public_url: str = "",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.project_name = project_name.strip() or "ModelsHub"
        self.default_webhook_url = default_webhook_url.strip()
        self.webhook_secret = webhook_secret.strip()
        self.hub_public_url = hub_public_url.strip().rstrip("/")
        self._client = http_client

    @property
    def configured(self) -> bool:
        return bool(self.default_webhook_url)

    def build_payload(self, event: str, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "event": event,
            "project_name": self.project_name,
            "timestamp_utc": utc_now_iso(),
            "hub_url": self.hub_public_url,
            "job": {
                "job_id": job.get("job_id"),
                "status": job.get("status"),
                "model_family": job.get("model_family"),
                "backend": job.get("backend"),
                "gpu": job.get("gpu"),
                "author_name": job.get("author_name"),
                "git_branch": job.get("git_branch"),
                "summary_metrics": job.get("summary_metrics") or {},
                "mlflow_url": job.get("mlflow_url"),
                "error": job.get("error"),
            },
        }

    def send_payload(self, webhook_url: str, payload: dict[str, Any]) -> dict[str, Any]:
        target = webhook_url.strip()
        if not target:
            return {"ok": False, "error": "No generic webhook URL provided or configured."}
        body_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-ModelsHub-Event": str(payload.get("event", ""))}
        if self.webhook_secret:
            headers["X-ModelsHub-Signature"] = compute_webhook_signature(
                self.webhook_secret, body_bytes
            )
        close_client = self._client is None
        client = self._client if self._client is not None else httpx.Client(timeout=10.0)
        try:
            resp = client.post(target, content=body_bytes, headers=headers)
            if resp.status_code >= 400:
                return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:250]}"}
            return {"ok": True}
        except httpx.HTTPError as exc:
            logger.warning("Generic webhook error: %s", exc)
            return {"ok": False, "error": str(exc)}
        finally:
            if close_client:
                client.close()
