"""Telegram bot: /offen (also every morning), /abgabe, /semester, /hilfe.

Answers only the chat configured in ATHENA_TELEGRAM_CHAT_ID; everything else is
ignored. Without a chat id, /start replies with the sender's chat id so it can be
configured. Uses long polling, so no public endpoint is needed.
"""

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telegram import BotCommand, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, filters

from athena import health
from athena import telegram_text as text
from athena.assignments import (
    UnknownModule,
    current_semester,
    open_overview,
    semester_status,
    submit_sheet,
)
from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.session import create_engine, create_sessionmaker
from athena.semester import load_semesters

WATCH_SECONDS = 300
"""How often the bot checks the worker's heartbeat and the last crawl."""

App = Application[Any, Any, Any, Any, Any, Any]
"""The bot application (python-telegram-bot's defaults; its type parameters add nothing here)."""

log = get_logger("athena.bot")

COMMANDS = [
    BotCommand("offen", "Offene und erwartete Übungsblätter"),
    BotCommand("abgabe", "Blatt abhaken: /abgabe modul nr [punkte]"),
    BotCommand("semester", "Überblick über alle Module"),
    BotCommand("hilfe", "Hilfe"),
]

NO_SEMESTER = "Noch kein Semester angelegt. Lege eine Semester-Datei an (siehe Doku)."


async def offen_text(
    settings: Settings, sessions: async_sessionmaker[AsyncSession], now: dt.datetime
) -> str:
    tz = ZoneInfo(settings.timezone)
    async with sessions() as session:
        sem = await current_semester(session, now.astimezone(tz).date())
        if sem is None:
            return NO_SEMESTER
        overview = await open_overview(
            session,
            sem.id,
            load_semesters(settings.semesters_dir),
            now,
            tz,
            max_age_days=settings.open_sheet_max_age_days,
        )
    return text.offen(overview, now, tz, sem.label)


async def semester_text(
    settings: Settings, sessions: async_sessionmaker[AsyncSession], now: dt.datetime
) -> str:
    tz = ZoneInfo(settings.timezone)
    async with sessions() as session:
        sem = await current_semester(session, now.astimezone(tz).date())
        if sem is None:
            return NO_SEMESTER
        return text.semester(await semester_status(session, sem.id), sem.label)


async def abgabe_text(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    args: list[str],
    now: dt.datetime,
) -> str:
    try:
        module_key, number, points, max_points = text.parse_abgabe(args)
    except text.UsageError as e:
        return str(e)
    tz = ZoneInfo(settings.timezone)
    async with sessions() as session:
        sem = await current_semester(session, now.astimezone(tz).date())
        if sem is None:
            return NO_SEMESTER
        try:
            module, _ = await submit_sheet(session, sem.id, module_key, number, points, max_points)
        except UnknownModule as e:
            return str(e)
    return text.abgabe_confirmation(module.name, number, points, max_points)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def build_application(settings: Settings) -> App:
    if settings.telegram_bot_token is None:
        raise ValueError("ATHENA_TELEGRAM_BOT_TOKEN is not set")

    async def post_init(app: App) -> None:
        engine = create_engine(settings.database_url)
        app.bot_data["engine"] = engine
        app.bot_data["sessions"] = create_sessionmaker(engine)
        if settings.telegram_chat_id is not None:
            await app.bot.set_my_commands(COMMANDS)  # command menu in the Telegram app

    async def post_shutdown(app: App) -> None:
        if engine := app.bot_data.get("engine"):
            await engine.dispose()

    app = (
        Application.builder()
        .token(settings.telegram_bot_token.get_secret_value())
        .base_url(settings.telegram_base_url)
        .base_file_url(settings.telegram_base_file_url)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    async def reply(update: Update, message: str) -> None:
        if update.effective_message:
            await update.effective_message.reply_text(message, parse_mode=ParseMode.HTML)

    async def bot_beat(context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            async with context.application.bot_data["sessions"]() as session:
                await health.beat(session, "bot")
        except Exception:
            log.exception("could not write heartbeat", component="bot")

    assert app.job_queue is not None, "install python-telegram-bot[job-queue]"
    app.job_queue.run_repeating(
        bot_beat, interval=health.HEARTBEAT_SECONDS, first=1, name="heartbeat"
    )

    if settings.telegram_chat_id is None:

        async def show_chat_id(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
            chat_id = update.effective_chat.id if update.effective_chat else "?"
            await reply(
                update,
                f"Deine Chat-ID: <code>{chat_id}</code>\n"
                "Trage sie als ATHENA_TELEGRAM_CHAT_ID ein und starte den Bot neu.",
            )

        app.add_handler(CommandHandler(["start", "hilfe", "help"], show_chat_id))
        log.warning("ATHENA_TELEGRAM_CHAT_ID not set: bot only replies with the chat id")
        return app

    owner_chat: int = settings.telegram_chat_id
    owner = filters.Chat(chat_id=owner_chat)

    def sessions(context: ContextTypes.DEFAULT_TYPE) -> async_sessionmaker[AsyncSession]:
        return context.application.bot_data["sessions"]

    async def cmd_help(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, text.HELP)

    async def cmd_offen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, await offen_text(settings, sessions(context), _now()))

    async def cmd_semester(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, await semester_text(settings, sessions(context), _now()))

    async def cmd_abgabe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = await abgabe_text(settings, sessions(context), context.args or [], _now())
        await reply(update, message)

    async def daily(context: ContextTypes.DEFAULT_TYPE) -> None:
        message = await offen_text(settings, sessions(context), _now())
        await context.bot.send_message(owner_chat, message, parse_mode=ParseMode.HTML)

    async def watch(context: ContextTypes.DEFAULT_TYPE) -> None:
        """Alert when the worker stops beating, crawls stop finishing or backups fail
        (see athena.health)."""
        async with sessions(context)() as session:
            beats = await health.heartbeats(session)
            last = await health.last_crawl_at(session)
        now = dt.datetime.now(dt.UTC)
        checks = [
            (
                "health_problem",
                health.problem(now, beats.get("worker"), last, settings.crawl_interval_minutes),
                health.HEALTH_RECOVERED,
            ),
            (
                "backup_problem",
                health.backup_problem(now, beats.get("backup")),
                health.BACKUP_RECOVERED,
            ),
        ]
        for key, current, recovered in checks:
            message = health.watch_alert(context.bot_data.get(key), current, recovered)
            context.bot_data[key] = current
            if message:
                await context.bot.send_message(owner_chat, message, parse_mode=ParseMode.HTML)

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("bot handler failed", error=repr(context.error))
        if isinstance(update, Update):
            await reply(update, "⚠️ Da ist etwas schiefgelaufen. Details in den Logs.")

    app.add_handler(CommandHandler(["start", "hilfe", "help"], cmd_help, filters=owner))
    app.add_handler(CommandHandler("offen", cmd_offen, filters=owner))
    app.add_handler(CommandHandler("semester", cmd_semester, filters=owner))
    app.add_handler(CommandHandler("abgabe", cmd_abgabe, filters=owner))
    app.add_error_handler(on_error)

    daily_time = settings.telegram_daily_time.replace(tzinfo=ZoneInfo(settings.timezone))
    app.job_queue.run_daily(daily, time=daily_time, name="daily-offen")
    app.job_queue.run_repeating(watch, interval=WATCH_SECONDS, first=WATCH_SECONDS, name="watch")
    return app


def run_bot(settings: Settings) -> None:
    app = build_application(settings)
    log.info("telegram bot started", daily_time=str(settings.telegram_daily_time))
    app.run_polling(allowed_updates=Update.ALL_TYPES)
