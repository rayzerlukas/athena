# athena

Study tracker for KIT and, above all, **a source for Claude**: athena downloads course
material from ILIAS, makes it searchable page by page and exposes it to Claude as a
custom connector (MCP), so you can ask questions about your lectures and exercise sheets
in any Claude app, on your own subscription.

## Status

| Milestone | Status |
|---|---|
| 1. Semester files, data model, migrations, YAML → DB sync | done |
| 2. ILIAS crawler (KIT login with TOTP via PFERD), file index, sheet detection | done |
| 3. Text extraction and full-text search (German + English) | done |
| 4. MCP connector for Claude (search, read, modules, files, open assignments) | done |
| 5. Telegram bot: `/offen` every morning, `/abgabe`, `/semester`, problem alerts; sheet rhythm in the semester files | done |

## Quick start

```bash
cp .env.example .env    # ILIAS credentials, connector token
mkdir -p data
docker compose up -d --build
```

Then follow the first-start checklist in [docs/athena/operations.md](../docs/athena/operations.md).

## Documentation

| Topic | Document |
|---|---|
| Running, CLI, troubleshooting | [operations.md](../docs/athena/operations.md) |
| Server deployment, update, rollback | [deployment.md](../docs/athena/deployment.md) |
| Settings (`ATHENA_*`) | [configuration.md](../docs/athena/configuration.md) |
| Semester YAML reference | [semester-files.md](../docs/athena/semester-files.md) |
| ILIAS crawler and sheet detection | [ilias-crawler.md](../docs/athena/ilias-crawler.md) |
| Text extraction and search | [search.md](../docs/athena/search.md) |
| MCP connector and adding it to Claude | [connector.md](../docs/athena/connector.md) |
| Status page in the browser | [status-page.md](../docs/athena/status-page.md) |
| Telegram bot | [telegram.md](../docs/athena/telegram.md) |
| Database tables | [data-model.md](../docs/athena/data-model.md) |

## Code layout

```
athena/src/athena/
├── app.py           CLI (run, migrate, sync-semesters, crawl, extract, search, mcp, bot)
├── config.py        settings (ATHENA_*)
├── semester.py      semester YAML schema and schedule expansion
├── sync.py          YAML → database
├── ilias/           PFERD integration: authenticators, crawler config
├── crawl_job.py     one cycle: crawl → index → extract
├── indexer.py       files on disk → files table, sheet detection
├── extract.py       text per page → document_pages
├── search.py        full-text search, page reading
├── connector/       MCP server (tools) and HTTP app (auth)
├── assignments.py   open/expected sheets, submissions, semester status
├── telegram_bot.py  Telegram bot; telegram_text.py: German texts
├── notify.py        problem alerts from the worker
└── db/              models, sessions, Alembic migrations
```
