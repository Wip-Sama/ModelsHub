"""User-facing multi-channel notification status and test endpoints (Telegram, Discord, Webhook)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from modelshub.server.auth.deps import AuthContext, get_current_user
from modelshub.server.notifications.dispatcher import NotificationDispatcher
from modelshub.server.notifications.telegram import TelegramNotifier
from modelshub.server.schemas import NotificationTestRequest, TelegramTestRequest

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _telegram(request: Request) -> TelegramNotifier:
    return request.app.state.telegram


def _dispatcher(request: Request) -> NotificationDispatcher:
    return request.app.state.notifier


@router.get("/status")
def notifications_status(
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    disp = _dispatcher(request)
    prefs = user.preferences
    return {
        "telegram": {
            "bot_configured": disp.telegram.configured,
            "default_chat_configured": bool(disp.telegram.default_chat_id),
            "user_chat_id": str(prefs.get("telegram_chat_id") or ""),
        },
        "discord": {
            "server_default_configured": disp.discord.configured,
            "user_webhook_configured": bool(str(prefs.get("discord_webhook_url") or "").strip()),
        },
        "webhook": {
            "server_default_configured": disp.webhook.configured,
            "user_webhook_configured": bool(str(prefs.get("webhook_url") or "").strip()),
        },
        "preferences": {
            "telegram_notify_complete": bool(prefs.get("telegram_notify_complete", True)),
            "telegram_notify_fail": bool(prefs.get("telegram_notify_fail", True)),
            "telegram_notify_stop": bool(prefs.get("telegram_notify_stop", True)),
            "telegram_notify_submit": bool(prefs.get("telegram_notify_submit", False)),
        },
    }


@router.post("/test")
def notifications_test(
    request: Request,
    payload: NotificationTestRequest,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    disp = _dispatcher(request)
    prefs = user.preferences
    explicit = (payload.target or "").strip()

    if payload.channel == "telegram":
        user_chat = str(prefs.get("telegram_chat_id") or "").strip()
        target = explicit or user_chat or disp.telegram.default_chat_id
        text = (
            f"🔔 <b>{disp.telegram.project_name} — Test Notification</b>\n"
            f"Requested by: <b>{user.display_name}</b> ({user.email})"
        )
        res = disp.telegram.send_message(target, text)
        return {
            "ok": bool(res.get("ok")),
            "channel": "telegram",
            "detail": f"Delivered to chat {target}." if res.get("ok") else str(res.get("error")),
        }

    sample_job = {
        "job_id": "test-notification",
        "status": "completed",
        "model_family": "test",
        "backend": "hub",
        "gpu": "none",
        "author_name": user.display_name,
        "git_branch": "main",
        "summary_metrics": {},
    }

    if payload.channel == "discord":
        target = explicit or str(prefs.get("discord_webhook_url") or "").strip() or disp.discord.default_webhook_url
        res = disp.discord.send_payload(target, disp.discord.build_embed("complete", sample_job))
        return {
            "ok": bool(res.get("ok")),
            "channel": "discord",
            "detail": "Discord test embed delivered." if res.get("ok") else str(res.get("error")),
        }

    target = explicit or str(prefs.get("webhook_url") or "").strip() or disp.webhook.default_webhook_url
    res = disp.webhook.send_payload(target, disp.webhook.build_payload("test", sample_job))
    return {
        "ok": bool(res.get("ok")),
        "channel": "webhook",
        "detail": "Webhook test payload delivered." if res.get("ok") else str(res.get("error")),
    }


@router.get("/telegram/status")
def telegram_status(
    request: Request,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    notifier = _telegram(request)
    prefs = user.preferences
    return {
        "bot_configured": notifier.configured,
        "default_chat_configured": bool(notifier.default_chat_id),
        "user_chat_id": str(prefs.get("telegram_chat_id") or ""),
        "preferences": {
            "telegram_notify_complete": bool(prefs.get("telegram_notify_complete", True)),
            "telegram_notify_fail": bool(prefs.get("telegram_notify_fail", True)),
            "telegram_notify_stop": bool(prefs.get("telegram_notify_stop", True)),
            "telegram_notify_submit": bool(prefs.get("telegram_notify_submit", False)),
        },
    }


@router.post("/telegram/test")
def telegram_test(
    request: Request,
    payload: TelegramTestRequest | None = None,
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    notifier = _telegram(request)
    explicit = (payload.chat_id or "").strip() if payload else ""
    user_chat = str(user.preferences.get("telegram_chat_id") or "").strip()
    target = explicit or user_chat or notifier.default_chat_id
    text = (
        f"🔔 <b>{notifier.project_name} — Test Notification</b>\n"
        f"Requested by: <b>{user.display_name}</b> ({user.email})\n"
        "Telegram notifications are working correctly."
    )
    res = notifier.send_message(target, text)
    if res.get("ok"):
        return {"ok": True, "chat_id": target, "detail": f"Test message delivered to chat {target}."}
    return {"ok": False, "chat_id": target, "detail": str(res.get("error") or "Send failed.")}
