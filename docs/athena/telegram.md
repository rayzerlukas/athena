# Telegram bot

A small bot for fixed commands. It does not chat with Claude: that would need the
pay-per-token API, whereas questions about the material go through the
[connector](connector.md) on the Claude subscription.

## Commands

| Command | Does |
|---|---|
| `/offen` | Open exercise sheets (known, not marked as submitted, deadline not over), the next expected sheet per module from the [sheet rhythm](semester-files.md#sheet-rhythm-sheets), exam registration deadlines and exams within 14 days |
| `/abgabe <modul> <nr> [punkte]` | Mark a sheet as submitted, optionally with points: `/abgabe os 5`, `/abgabe os 5 18`, `/abgabe os 5 17,5/20`. Works for sheets athena hasn't seen yet |
| `/semester` | Per module: sheets submitted / known, points so far and the admission threshold (✅ / ⚠️) |
| `/hilfe`, `/start` | Help |

Every day at `ATHENA_TELEGRAM_DAILY_TIME` (default 07:30) the bot sends the `/offen`
overview, **also when nothing is open**.

Example:

```
📋 Offen · Mi 22.10. · WS25/26

• ❗ Betriebssysteme Blatt 1: Abgabe Mi 22.10. 23:59 (heute)
• Betriebssysteme Blatt 2: Abgabe Mi 29.10. 23:59 (in 7 Tagen)

Erwartet
• Betriebssysteme Blatt 3: erscheint Di 28.10., Abgabe Mi 05.11. 23:59

Fristen
• 🎓 Betriebssysteme: Klausuranmeldung bis Do 30.10. 23:59
```

All commands use the **current semester**: the one whose lecture period (plus 60 days
for exams) contains today, otherwise the latest started one.

## Problem alerts

The worker sends a message when crawling ILIAS starts failing (login, network, PFERD
error) and once more when it works again. A persisting problem causes one message, not
one per crawl cycle. Alerts need `ATHENA_TELEGRAM_BOT_TOKEN` and
`ATHENA_TELEGRAM_CHAT_ID`; without them the worker only logs.

## Setup

1. In Telegram, talk to **@BotFather**: `/newbot`, choose a name; copy the token into
   `ATHENA_TELEGRAM_BOT_TOKEN`.
2. Leave `ATHENA_TELEGRAM_CHAT_ID` empty and start the bot
   (`uv run python -m athena bot` or the `athena-bot` service).
3. Send `/start` to your bot. It replies with your chat id. Put it into
   `ATHENA_TELEGRAM_CHAT_ID` and restart the bot.
4. Send `/offen`.

## Security

- The bot only reacts to messages from `ATHENA_TELEGRAM_CHAT_ID`; everything else is
  ignored (except `/start` while no chat id is configured).
- It uses long polling, so it needs no public endpoint and no open port.
- The token allows controlling the bot: keep it secret; revoke it via @BotFather if
  it leaks.

## Implementation

| File | Contents |
|---|---|
| `athena/telegram_bot.py` | Application (python-telegram-bot 22, job queue for the daily message), handlers |
| `athena/telegram_text.py` | German message texts and `/abgabe` parsing |
| `athena/assignments.py` | Queries: current semester, open/expected sheets, deadlines, submissions, semester status |
| `athena/notify.py` | Alerts from the worker, sent only on status changes |

`/abgabe` writes `submitted`, `points` and `max_points` on the sheet item and logs a
`sheet_submitted` event (source `bot`).
