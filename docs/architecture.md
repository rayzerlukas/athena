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
│  /data/files (PDFs)          ▲              /     status page (tailnet)│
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

- Every pull request runs lint, types and tests (with a Postgres service), E2E, and builds
  the image without pushing.
- A merge to `main` pushes `:main` and `:sha-<commit>`.
- The manual **Release** workflow tags `vX.Y.Z`, creates a GitHub Release and
  pushes `:X.Y.Z`, `:X.Y` and `:latest`. Servers run released versions only.

Details: [development.md](development.md); all checks: [quality.md](quality.md).

## athena at runtime

One image, two processes (plus Postgres and the backup service):

| Process | Command | Does |
|---|---|---|
| worker | `python -m athena run` | migrates the database, then every `ATHENA_CRAWL_INTERVAL_MINUTES`: crawl ILIAS → index files → extract text |
| web | `python -m athena web` | one HTTP port: `/` the read-only status page ([status-page.md](athena/status-page.md)), later the web app; `/mcp` the MCP connector for Claude (Streamable HTTP, [connector.md](athena/connector.md)); `/health` |

The web process is a single port because the Umbrel's `app_proxy` has one upstream per
app: `/` stays behind the Umbrel login, `/mcp*` is whitelisted there and protected by the
bearer token (#71). The token check sits in front of `/mcp` only; write routes of the
future web app will never be under `/mcp`.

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
The connector and the status page only read. The worker writes material, sheet deadlines
and submissions it finds in ILIAS, and logs changes to the append-only `events` table.

## Security model

- Secrets (KIT password, TOTP secret, connector token) live only in `.env` / env files
  on the machine running athena, never in git or images.
- The only path reachable from the internet is the connector at `/mcp`, behind a bearer
  token and HTTPS (Tailscale Funnel for that path only, or the Umbrel's `app_proxy`
  whitelist). The status page on the same port has no authentication and stays on the
  local network / tailnet / behind the Umbrel login ([deployment.md](athena/deployment.md#tailscale)).
- `athena web` listens on `127.0.0.1` by default and never starts without
  `ATHENA_MCP_TOKEN`, also on localhost: Funnel and `app_proxy` connect from the same
  machine, so a local address protects nothing.
- The worker logs in to ILIAS non-interactively; credentials are never logged.
- Images are public in GHCR, the repository stays private. Images hold the code and the
  backup script, never secrets ([decisions.md](decisions.md#public-images-private-repository)).
