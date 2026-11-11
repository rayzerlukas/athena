"""Alerts to the owner's Telegram chat (used by the worker for technical problems)."""

from telegram import Bot
from telegram.constants import ParseMode

from athena.common.logging import get_logger
from athena.config import Settings

log = get_logger("athena.notify")

CRAWL_FAILED = (
    "⚠️ <b>athena</b>: ILIAS-Crawl fehlgeschlagen. Neue Dateien werden nicht geladen.\n"
    "Details in den Logs (athena-worker)."
)
CRAWL_ERROR = "⚠️ <b>athena</b>: Crawl abgebrochen ({error}). Details in den Logs."
CRAWL_RECOVERED = "✅ <b>athena</b>: ILIAS-Crawl funktioniert wieder."


def crawl_alert(previous: str | None, current: str, error: str | None = None) -> str | None:
    """Alert text for a change of the crawl status ("ok", "failed", "error"), else None.

    Only transitions are reported, so a persisting problem causes one message, not one
    per crawl cycle. The first cycle after start (previous None) reports failures only.
    """
    if current == previous:
        return None
    if current == "failed":
        return CRAWL_FAILED
    if current == "error":
        return CRAWL_ERROR.format(error=error or "unbekannter Fehler")
    if current == "ok" and previous in ("failed", "error"):
        return CRAWL_RECOVERED
    return None


async def send(settings: Settings, text: str) -> bool:
    """Send an HTML message to the configured chat. Never raises."""
    if not settings.telegram_configured:
        return False
    assert settings.telegram_bot_token is not None and settings.telegram_chat_id is not None
    try:
        async with Bot(
            settings.telegram_bot_token.get_secret_value(),
            base_url=settings.telegram_base_url,
            base_file_url=settings.telegram_base_file_url,
        ) as bot:
            await bot.send_message(settings.telegram_chat_id, text, parse_mode=ParseMode.HTML)
        return True
    except Exception:
        log.exception("could not send telegram message")
        return False
