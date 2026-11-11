# Telegram bot

A small bot for fixed commands. It does not chat with Claude: that would need the
pay-per-token API, whereas questions about the material go through the
[connector](connector.md) on the Claude subscription.

## Commands

| Command | Does |
|---|---|
| `/offen` | Per module the **next** open exercise sheet (earliest deadline; without a known deadline the newest), with "(+N weitere)" if more are open; the next expected sheet per module from the [sheet rhythm](semester-files.md#sheet-rhythm-sheets); exam registration deadlines and exams within 14 days |
| `/abgabe <modul> <nr> [punkte]` | Sheets with an own submission in ILIAS are marked as submitted automatically ([own submissions](ilias-crawler.md#own-submissions)); `/abgabe` is for points and for submissions outside ILIAS. Marks a sheet as submitted, optionally with points: `/abgabe os 5`, `/abgabe os 5 18`, `/abgabe os 5 17,5/20`. Works for sheets athena hasn't seen yet. Rejects sheet numbers below 1, negative points and more points than the maximum |
| `/semester` | Per module: sheets submitted / known, points so far and the admission threshold (✅ / ⚠️) |
| `/hilfe`, `/start` | Help |

Every day at `ATHENA_TELEGRAM_DAILY_TIME` (default 07:30) the bot sends the `/offen`
overview, **also when nothing is open**.

Deadlines that only come from the semester-file rhythm (not from ILIAS or the sheet
itself, see [sheet deadlines](ilias-crawler.md#sheet-deadlines)) are marked
"(…, geschätzt)".

Example:

```
📋 Offen · Mi 22.10. · WS25/26

• ❗ Betriebssysteme Blatt 1: Abgabe Mi 22.10. 23:59 (heute) (+1 weitere)
• Rechnerorganisation Blatt 2: Abgabe Fr 24.10. 12:00 (in 2 Tagen)

Erwartet
• Betriebssysteme Blatt 3: erscheint Di 28.10., Abgabe Mi 05.11. 23:59

Fristen
• 🎓 Betriebssysteme: Klausuranmeldung bis Do 30.10. 23:59
```

A sheet is **open** if it is not marked as submitted and
- its deadline is not over, or
- it has no known deadline and appeared at most `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` (default 14)
  days ago,

and its module doesn't set `track_sheets: false` (e.g. courses that only contain old
material). The connector's `open_assignments` uses the same rules.

All commands use the **current semester**: the one whose lecture period (plus 60 days
for exams) contains today, otherwise the latest started one.

## Problem alerts

The worker sends a message when crawling ILIAS starts failing (login, network, PFERD
error) and once more when it works again. A persisting problem causes one message, not
one per crawl cycle. Alerts need `ATHENA_TELEGRAM_BOT_TOKEN` and
`ATHENA_TELEGRAM_CHAT_ID`; without them the worker only logs.

The bot also watches the worker and the backups every 5 minutes ([operations.md](operations.md#health-checks)):

| Message | When |
|---|---|
| ⚠️ Worker meldet sich seit … nicht mehr | no worker heartbeat for 5 minutes (worker hangs, crashed or stopped) |
| ⚠️ Seit … kein Crawl abgeschlossen | crawling is enabled and no crawl finished for two crawl intervals (counted from the later of the worker's start and the last crawl) |
| ✅ Worker und Crawl laufen wieder | the problem is gone |
| ⚠️ Datenbank-Backup fehlgeschlagen | the last backup run failed ([operations.md](operations.md#backups-and-restore)) |
| ⚠️ Letztes erfolgreiches Datenbank-Backup ist … alt | no successful backup for 26 hours |
| ✅ Datenbank-Backups laufen wieder | backups work again |

Again only changes are reported; the first check after the bot starts reports problems
only. These checks run in the bot, so they still work when the worker hangs.

## Setup

1. In Telegram, talk to **@BotFather**: `/newbot`, choose a name; copy the token into
   `ATHENA_TELEGRAM_BOT_TOKEN`.
2. Leave `ATHENA_TELEGRAM_CHAT_ID` empty and start the bot
   (`uv run python -m athena bot` or the `athena-bot` service).
3. Send `/start` to your bot. It replies with your chat id. Put it into
   `ATHENA_TELEGRAM_CHAT_ID` and restart the bot.
4. Send `/offen`.

## Security

- The bot token never appears in logs: HTTP client loggers (which would log request URLs
  containing the token) are kept at WARNING (`athena.common.logging`); the E2E tests check
  the container logs.
- The bot only reacts to messages from `ATHENA_TELEGRAM_CHAT_ID`; everything else is
  ignored (except `/start` while no chat id is configured).
- It uses long polling, so it needs no public endpoint and no open port.
- The token allows controlling the bot: keep it secret; revoke it via @BotFather if
  it leaks.

## Implementation

| File | Contents |
|---|---|
| `src/athena/telegram_bot.py` | Application (python-telegram-bot 22, job queue for the daily message), handlers |
| `src/athena/telegram_text.py` | German message texts and `/abgabe` parsing |
| `src/athena/assignments.py` | Queries: current semester, open/expected sheets, deadlines, submissions, semester status |
| `src/athena/notify.py` | Alerts from the worker, sent only on status changes |

`/abgabe` writes `submitted`, `points` and `max_points` on the sheet item and logs a
`sheet_submitted` event (source `bot`).
