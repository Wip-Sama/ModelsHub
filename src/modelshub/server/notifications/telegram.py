"""Generic Telegram Bot notification sender for ModelsHub job lifecycle events."""

from __future__ import annotations

import html
import logging
import threading
from typing import Any

import httpx

logger = logging.getLogger(__name__)

EVENT_PREF_MAP: dict[str, tuple[str, bool]] = {
    "submit": ("telegram_notify_submit", False),
    "complete": ("telegram_notify_complete", True),
    "fail": ("telegram_notify_fail", True),
    "stop": ("telegram_notify_stop", True),
}

EVENT_HEADER: dict[str, str] = {
    "submit": "🚀 <b>Job Submitted</b>",
    "complete": "✅ <b>Job Completed</b>",
    "fail": "❌ <b>Job Failed</b>",
    "stop": "🛑 <b>Job Stopped</b>",
}


class TelegramNotifier:
    """Sends HTML-formatted notifications through the Telegram Bot HTTP API."""

    def __init__(
        self,
        *,
        project_name: str = "ModelsHub",
        bot_token: str = "",
        default_chat_id: str = "",
        hub_public_url: str = "",
        api_base: str = "https://api.telegram.org",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.project_name = project_name.strip() or "ModelsHub"
        self.bot_token = bot_token.strip()
        self.default_chat_id = default_chat_id.strip()
        self.hub_public_url = hub_public_url.strip().rstrip("/")
        self.api_base = api_base.strip().rstrip("/") or "https://api.telegram.org"
        self._client = http_client

    @property
    def configured(self) -> bool:
        return bool(self.bot_token)

    def send_message(self, chat_id: str, text: str) -> dict[str, Any]:
        """Send one Telegram message and return ``{'ok': bool, ...}`` without raising."""
        target = chat_id.strip()
        if not self.bot_token:
            return {"ok": False, "error": "TELEGRAM_BOT_TOKEN is not configured on the server."}
        if not target:
            return {"ok": False, "error": "No Telegram chat_id provided or configured."}

        url = f"{self.api_base}/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": target,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        close_client = self._client is None
        client = self._client if self._client is not None else httpx.Client(timeout=10.0)
        try:
            resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                detail = resp.text[:300]
                try:
                    parsed = resp.json()
                    if isinstance(parsed, dict) and parsed.get("description"):
                        detail = str(parsed["description"])
                except ValueError:
                    pass
                logger.warning("Telegram sendMessage failed (HTTP %s): %s", resp.status_code, detail)
                return {"ok": False, "error": f"HTTP {resp.status_code}: {detail}"}
            return {"ok": True, "chat_id": target}
        except httpx.HTTPError as exc:
            logger.warning("Telegram sendMessage network error: %s", exc)
            return {"ok": False, "error": str(exc)}
        finally:
            if close_client:
                client.close()

    def format_job_message(self, event: str, job: dict[str, Any]) -> str:
        """Build a concise, project-agnostic HTML-escaped Telegram message for a job event."""
        header = EVENT_HEADER.get(event, f"ℹ️ <b>Job Update ({html.escape(event)})</b>")
        proj = html.escape(self.project_name)
        model = html.escape(str(job.get("model_family") or "custom"))
        author = html.escape(str(job.get("author_name") or job.get("created_by") or "unknown"))
        backend = html.escape(str(job.get("backend") or ""))
        gpu = html.escape(str(job.get("gpu") or ""))
        job_id = html.escape(str(job.get("job_id") or ""))
        branch = html.escape(str(job.get("git_branch") or ""))

        lines = [
            f"{header} · <i>{proj}</i>",
            f"<b>Model:</b> <code>{model}</code> ({branch})",
            f"<b>Author:</b> {author} · <b>Compute:</b> {backend} ({gpu})",
            f"<b>Job ID:</b> <code>{job_id}</code>",
        ]

        summary = job.get("summary_metrics") or {}
        metrics = summary.get("metrics") if isinstance(summary.get("metrics"), dict) else summary
        if isinstance(metrics, dict):
            metric_bits: list[str] = []
            for key, val in metrics.items():
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    metric_bits.append(f"{html.escape(str(key))}=<code>{val:.4f}</code>")
                if len(metric_bits) >= 4:
                    break
            if metric_bits:
                lines.append("<b>Metrics:</b> " + " · ".join(metric_bits))

        err = job.get("error")
        if err and event in ("fail", "stop"):
            lines.append(f"<b>Detail:</b> {html.escape(str(err)[:220])}")

        links: list[str] = []
        if self.hub_public_url:
            links.append(f'<a href="{html.escape(self.hub_public_url)}">Open Hub</a>')
        mlflow_url = job.get("mlflow_url")
        if mlflow_url:
            links.append(f'<a href="{html.escape(str(mlflow_url))}">MLflow Run</a>')
        if links:
            lines.append(" · ".join(links))

        return "\n".join(lines)

    def resolve_targets(self, event: str, user_prefs: dict[str, Any]) -> list[str]:
        if not self.configured:
            return []
        pref_key, default_enabled = EVENT_PREF_MAP.get(event, ("", True))
        enabled = bool(user_prefs.get(pref_key, default_enabled)) if pref_key else True
        if not enabled:
            return []

        targets: list[str] = []
        user_chat = str(user_prefs.get("telegram_chat_id") or "").strip()
        if user_chat:
            targets.append(user_chat)
        if self.default_chat_id and self.default_chat_id not in targets:
            targets.append(self.default_chat_id)
        return targets

    def notify_job_event(
        self,
        event: str,
        job: dict[str, Any],
        user_prefs: dict[str, Any],
        *,
        async_send: bool = True,
    ) -> list[dict[str, Any]]:
        targets = self.resolve_targets(event, user_prefs)
        if not targets:
            return []
        text = self.format_job_message(event, job)

        def _send_all() -> list[dict[str, Any]]:
            return [self.send_message(chat_id, text) for chat_id in targets]

        if async_send:
            threading.Thread(
                target=_send_all,
                name=f"tg-notify-{event}",
                daemon=True,
            ).start()
            return []
        return _send_all()
