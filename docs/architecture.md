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
│  Postgres ◄──────── athena-web  /mcp  connector (read-only, token)     │
│  /data/files (PDFs)          ▲              /     web app (tailnet)    │
│                              │              /health                    │
└──────────────────────────────┼─────────────────────────────────────────┘
                               │ HTTPS (Tailscale Funnel, /mcp only)
                     Claude (app / web / mobile, own subscription)
```

## Repository

One app per repository ([decisions.md](decisions.md)). athena is a single uv project:
code in `src/athena/`, tests in `tests/`; `uv.lock` pins every dependency. Material of
other apps waits in `_migrate/`.

## Build and release

- Every pull request runs lint, types and tests (with a Postgres service), E2E (over
  HTTP and in Chromium with Playwright), and builds the image without pushing.
- A merge to `main` pushes `:main` and `:sha-<commit>`.
- The manual **Release** workflow tags `vX.Y.Z`, creates a GitHub Release and
  pushes `:X.Y.Z`, `:X.Y` and `:latest`. Servers run released versions only.

Details: [development.md](development.md); all checks: [quality.md](quality.md).

## athena at runtime

One image, two processes (plus Postgres and the backup service):

| Process | Command | Does |
|---|---|---|
| worker | `python -m athena run` | migrates the database, then every `ATHENA_CRAWL_INTERVAL_MINUTES`: crawl ILIAS → index files → extract text; in between it runs the jobs the web process queues (crawl now, test the ILIAS login) |
| web | `python -m athena web` | one HTTP port: `/` the admin web app ([web-app.md](athena/web-app.md)); `/mcp` the MCP connector for Claude (Streamable HTTP, [connector.md](athena/connector.md)); `/health` |

The web process is a single port because the Umbrel's `app_proxy` has one upstream per
app: `/` stays behind the Umbrel login, `/mcp*` is whitelisted there and protected by the
bearer token (#71). The token check sits in front of `/mcp` only; no route of the web
app, and none of its write routes, is under `/mcp`.

Data flow:

1. **Modules** (`athena modules add <key> <ilias_ref>…`, by hand) → `modules` table:
   key, name, ILIAS course refs. No semesters: at the start of a semester the old modules
   are removed and the new ones added ([operations.md](athena/operations.md#modules)).
2. **ILIAS** → files in `<data_dir>/<module>/…`
   ([ilias-crawler.md](athena/ilias-crawler.md)).
3. **Indexer** → `files` table, exercise sheets detected from file names.
4. **Extractor** → `document_pages` with a full-text search index
   ([search.md](athena/search.md)).
5. **Connector** → Claude searches and reads pages, lists modules, files and open
   assignments ([connector.md](athena/connector.md)).
The connector only reads. The worker writes material, sheet deadlines
and submissions it finds in ILIAS, and logs changes to the append-only `events` table.

The web process never contacts ILIAS. It asks the worker through Postgres: it inserts a
row into `jobs`, the worker picks it up within seconds (`SELECT … FOR UPDATE SKIP
LOCKED`, polling), runs it between scheduled crawls, never in parallel with one, and
writes progress and the result to the row ([operations.md](athena/operations.md#jobs)).
Settings the web app changes (ILIAS login, crawl interval, videos, connector token) go
into the env file `ATHENA_ENV_FILE`; the worker re-reads them before each crawl or job,
the web process reads the token on each `/mcp` request
([configuration.md](athena/configuration.md#live-settings)).

## Security model

- Secrets (KIT password, TOTP secret, connector token) live only in `.env` / env files
  on the machine running athena, never in git, images or the database. The web app
  writes them to the env file (mode 600); events record which keys changed, never the
  values.
- The only path reachable from the internet is the connector at `/mcp`, behind a bearer
  token and HTTPS (Tailscale Funnel for that path only, or the Umbrel's `app_proxy`
  whitelist). The web app on the same port has no authentication and stays on the
  local network / tailnet / behind the Umbrel login ([deployment.md](athena/deployment.md#tailscale)).
- `athena web` listens on `127.0.0.1` by default. Without `ATHENA_MCP_TOKEN` (first
  start, until the web app generates one) it refuses every `/mcp` request, also on
  localhost: Funnel and `app_proxy` connect from the same machine, so a local address
  protects nothing.
- The worker logs in to ILIAS non-interactively; credentials are never logged.
- Images are public in GHCR, the repository stays private. Images hold the code and the
  backup script, never secrets ([decisions.md](decisions.md#public-images-private-repository)).
