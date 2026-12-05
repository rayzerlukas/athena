# Architecture

## Overview

```
┌──────────────────────────────── GitHub ────────────────────────────────┐
│ athena (private repository, one per app)                               │
│  └─ src/athena/  study tracker (athena.common: settings, logging, ...) │
│                                                                        │
│ GitHub Actions: CI (ruff, pytest + Postgres) → images → GHCR           │
│   ghcr.io/<owner>/athena  :main  :sha-<commit>  :X.Y.Z  :latest        │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ docker pull (released versions)
┌───────────────────── server (Umbrel) or local machine ─────────────────┐
│  athena-worker ── crawl ILIAS (PFERD) → index files → extract text     │
│        │                                                               │
│        ▼                                                               │
│  Postgres ◄──────── athena-mcp (read-only tools, bearer token)         │
│  /data/files (PDFs)          ▲        athena-bot ⇄ Telegram (polling)  │
│                              │        athena-status (browser, tailnet) │
└──────────────────────────────┼─────────────────────────────────────────┘
                               │ HTTPS (Tailscale Funnel)
                     Claude (app / web / mobile, own subscription)
```

## Repository

One app per repository ([decisions.md](decisions.md)). athena is a single uv project:
code in `src/athena/`, tests in `tests/`; `uv.lock` pins every dependency. Material of
other apps waits in `_migrate/`.

## Build and release

- Every pull request runs lint, types and tests (with a Postgres service), E2E, and builds
  the image without pushing.
- A merge to `main` pushes `:main` and `:sha-<commit>`.
- The manual **Release** workflow tags `vX.Y.Z`, creates a GitHub Release and
  pushes `:X.Y.Z`, `:X.Y` and `:latest`. Servers run released versions only.

Details: [development.md](development.md); all checks: [quality.md](quality.md).

## athena at runtime

One image, four processes:

| Process | Command | Does |
|---|---|---|
| worker | `python -m athena run` | migrates the database, syncs the semester YAML, then every `ATHENA_CRAWL_INTERVAL_MINUTES`: crawl ILIAS → index files → extract text |
| connector | `python -m athena mcp` | serves the MCP tools for Claude over Streamable HTTP at `/mcp` |
| status page | `python -m athena status` | read-only page in the browser: open sheets, last crawl, search ([status-page.md](athena/status-page.md)) |
| bot | `python -m athena bot` | Telegram commands (`/offen`, `/abgabe`, `/semester`), daily `/offen` message |

Data flow:

1. **Semester YAML** (written by hand) → modules, scheduled sessions, exam
   ([semester-files.md](athena/semester-files.md)).
2. **ILIAS** → files in `<data_dir>/<semester>/<module>/…`
   ([ilias-crawler.md](athena/ilias-crawler.md)).
3. **Indexer** → `files` table, exercise sheets detected from file names.
4. **Extractor** → `document_pages` with a full-text search index
   ([search.md](athena/search.md)).
5. **Connector** → Claude searches and reads pages, lists modules, files and open
   assignments ([connector.md](athena/connector.md)).
6. **Telegram bot** → `/offen` every morning, submissions via `/abgabe`
   ([telegram.md](athena/telegram.md)); the worker alerts there when crawling fails.

The connector only reads. The worker writes material and schedule data; the bot writes
only submissions/points. Both log changes to the append-only `events` table.

## Security model

- Secrets (KIT password, TOTP secret, connector token) live only in `.env` / env files
  on the machine running athena, never in git or images.
- The only service reachable from the internet is the connector, behind a bearer token
  and HTTPS (Tailscale Funnel). Everything else stays on the local network / tailnet.
- The worker logs in to ILIAS non-interactively; credentials are never logged.
- Images are public in GHCR, the repository stays private. Images hold the code and the
  backup script, never secrets ([decisions.md](decisions.md#public-images-private-repository)).
