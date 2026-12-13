"""
backend/telegram_bot.py
Secure 100% Free Telegram Command Controller for Jarvis for Shopify.

Security:
  - Strictly checks `chat_id == settings["telegram_chat_id"]`. Messages from any
    other chat are silently ignored (zero data leakage).
  - Webhook requests are authenticated with `X-Telegram-Bot-Api-Secret-Token`
    derived via HMAC-SHA256 from `telegram_bot_token` + `SHOPIFY_API_SECRET`.
  - `/scan` ONLY creates approval-gated proposals with signed mobile links;
    Telegram commands NEVER auto-write to Shopify.
"""

import hashlib
import hmac
import html as html_lib
import os
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx


def telegram_webhook_secret(bot_token: str) -> str:
    """Derive a valid Telegram secret_token (1-256 chars, [A-Za-z0-9_-]) from bot_token + app secret."""
    base = (os.getenv("SHOPIFY_API_SECRET") or os.getenv("JARVIS_ADMIN_KEY") or "jarvis-tg").strip()
    raw = hmac.new(base.encode("utf-8"), (bot_token or "").strip().encode("utf-8"), hashlib.sha256).hexdigest()
    return raw[:48]


def verify_telegram_secret(header_token: Optional[str], bot_token: str) -> bool:
    if not header_token or not bot_token:
        return False
    expected = telegram_webhook_secret(bot_token)
    return hmac.compare_digest(str(header_token).strip(), expected)


async def register_telegram_webhook(bot_token: str, app_url: str, timeout: float = 10.0) -> Dict[str, Any]:
    """Register Jarvis's Telegram webhook URL with Telegram Bot API using our HMAC secret_token."""
    token = (bot_token or "").strip()
    if not token or not app_url:
        return {"ok": False, "error": "missing_bot_token_or_app_url"}
    webhook_url = f"{app_url.rstrip('/')}/api/telegram/webhook"
    secret = telegram_webhook_secret(token)
    endpoint = f"https://api.telegram.org/bot{token}/setWebhook"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                endpoint,
                json={"url": webhook_url, "secret_token": secret, "allowed_updates": ["message"]},
            )
            data = resp.json() if resp.status_code == 200 else {"ok": False, "status": resp.status_code}
            return {"ok": bool(data.get("ok")), "webhook_url": webhook_url, "telegram_response": data}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _help_text() -> str:
    return (
        "🤖 <b>Comenzi Jarvis pe Telegram</b>\n\n"
        "• /status — comenzi 30 zile, coșuri abandonate, scor sănătate\n"
        "• /scan — caută oportunități acum și trimite linkuri de aprobare\n"
        "• /leaks — produse cu trafic GA4 dar 0 comenzi\n"
        "• /audit — sănătatea catalogului și avertismente Google Merchant\n"
        "• /raport — raportul săptămânal de luni\n"
        "• /help — lista de comenzi"
    )


async def handle_telegram_update(
    update: Dict[str, Any],
    settings: Dict[str, Any],
    handlers: Dict[str, Callable[[], Awaitable[str]]],
    send_fn: Callable[[str, str, str], Awaitable[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Process one Telegram webhook update strictly for the configured owner chat_id."""
    msg = (update or {}).get("message") or {}
    chat = msg.get("chat") or {}
    incoming_chat_id = str(chat.get("id") or "").strip()
    owner_chat_id = str((settings or {}).get("telegram_chat_id") or "").strip()
    bot_token = str((settings or {}).get("telegram_bot_token") or "").strip()

    if not owner_chat_id or not bot_token:
        return {"ok": False, "ignored": True, "reason": "telegram_not_configured"}
    if not incoming_chat_id or incoming_chat_id != owner_chat_id:
        return {"ok": True, "ignored": True, "reason": "unauthorized_chat"}

    text = str(msg.get("text") or "").strip()
    if not text:
        return {"ok": True, "ignored": True, "reason": "empty_text"}

    cmd = text.split()[0].lower().split("@")[0]
    try:
        if cmd in ("/start", "/help"):
            reply = _help_text()
        elif cmd == "/status" and "status" in handlers:
            reply = await handlers["status"]()
        elif cmd == "/scan" and "scan" in handlers:
            reply = await handlers["scan"]()
        elif cmd == "/raport" and "raport" in handlers:
            reply = await handlers["raport"]()
        elif cmd == "/leaks" and "leaks" in handlers:
            reply = await handlers["leaks"]()
        elif cmd == "/audit" and "audit" in handlers:
            reply = await handlers["audit"]()
        else:
            reply = (
                f"Nu recunosc comanda <code>{html_lib.escape(cmd[:40])}</code>.\n\n"
                + _help_text()
            )
    except Exception as e:
        reply = f"⚠️ Eroare la executarea comenzii {html_lib.escape(cmd)}: {html_lib.escape(str(e)[:180])}"

    send_res = await send_fn(bot_token, owner_chat_id, reply)
    return {"ok": True, "command": cmd, "sent": bool(send_res.get("ok"))}
