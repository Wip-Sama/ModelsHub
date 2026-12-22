"""Multi-channel notification dispatcher coordinating Telegram, Discord, and Generic Webhooks."""

from __future__ import annotations

import threading
from typing import Any

from modelshub.server.notifications.telegram import EVENT_PREF_MAP, TelegramNotifier
from modelshub.server.notifications.webhooks import (
    DiscordWebhookNotifier,
    GenericWebhookNotifier,
)


class NotificationDispatcher:
    """Fans out job lifecycle notifications to all configured channels respecting user preferences."""

    def __init__(
        self,
        *,
        telegram: TelegramNotifier,
        discord: DiscordWebhookNotifier,
        webhook: GenericWebhookNotifier,
    ) -> None:
        self.telegram = telegram
        self.discord = discord
        self.webhook = webhook

    @staticmethod
    def _event_enabled(event: str, user_prefs: dict[str, Any]) -> bool:
        pref_key, default_enabled = EVENT_PREF_MAP.get(event, ("", True))
        return bool(user_prefs.get(pref_key, default_enabled)) if pref_key else True

    def notify_job_event(
        self,
        event: str,
        job: dict[str, Any],
        user_prefs: dict[str, Any],
        *,
        async_send: bool = True,
    ) -> list[dict[str, Any]]:
        if not self._event_enabled(event, user_prefs):
            return []

        def _dispatch_all() -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            results.extend(self.telegram.notify_job_event(event, job, user_prefs, async_send=False))

            discord_urls: list[str] = []
            u_disc = str(user_prefs.get("discord_webhook_url") or "").strip()
            if u_disc:
                discord_urls.append(u_disc)
            if self.discord.default_webhook_url and self.discord.default_webhook_url not in discord_urls:
                discord_urls.append(self.discord.default_webhook_url)
            if discord_urls:
                embed = self.discord.build_embed(event, job)
                for url in discord_urls:
                    results.append({"channel": "discord", **self.discord.send_payload(url, embed)})

            webhook_urls: list[str] = []
            u_wh = str(user_prefs.get("webhook_url") or "").strip()
            if u_wh:
                webhook_urls.append(u_wh)
            if self.webhook.default_webhook_url and self.webhook.default_webhook_url not in webhook_urls:
                webhook_urls.append(self.webhook.default_webhook_url)
            if webhook_urls:
                payload = self.webhook.build_payload(event, job)
                for url in webhook_urls:
                    results.append({"channel": "webhook", **self.webhook.send_payload(url, payload)})
            return results

        if async_send:
            threading.Thread(
                target=_dispatch_all,
                name=f"notify-{event}",
                daemon=True,
            ).start()
            return []
        return _dispatch_all()
