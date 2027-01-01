# Reference

## Settings

Settings are environment variables with the prefix `ATHENA_`. They are read from, in
increasing priority: `.env` in the working directory, the file named by `ATHENA_ENV_FILE`,
and real environment variables. Empty values (`KEY=`) count as not set. Secrets are
marked 🔒; they belong in the env file, never in the database or git.

| Variable | Default | Meaning |
|---|---|---|
| `ATHENA_ENV_FILE` | – | Env file the web app writes live settings and secrets into (Umbrel: `/data/config/athena.env`) |
| `ATHENA_DATABASE_URL` | `postgresql+asyncpg://athena:athena@localhost:5432/athena` | Postgres connection (driver `asyncpg`) |
| `ATHENA_DATA_DIR` | `/data/files` | Downloads: `<data_dir>/<module>/…`; uploads: `<data_dir>/_uploads/<module>/…` |
| `ATHENA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `ATHENA_LOG_JSON` | `true` | JSON logs; `false` for readable console output |
| `ATHENA_TIMEZONE` | `Europe/Berlin` | Interprets dates on ILIAS pages; connector and web app show times in it, with UTC offset |
| `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` | `14` | Sheets without a deadline count as open for this many days after they appeared, then as finished |
| `ATHENA_HEALTHCHECK_URL` | – | URL the worker requests (GET) after every successful crawl, e.g. a healthchecks.io ping |
| `ATHENA_ILIAS_USERNAME` | – | KIT account (`uxxxx`); without it the worker only indexes local files |
| `ATHENA_ILIAS_PASSWORD` 🔒 | – | KIT password |
| `ATHENA_ILIAS_TOTP_SECRET` 🔒 | – | Base32 secret of a TOTP token (not a 6-digit code) |
| `ATHENA_ILIAS_URL` | `https://ilias.studium.kit.edu` | ILIAS for the login test; only changed for tests. Crawls always use KIT's ILIAS |
| `ATHENA_CRAWL_INTERVAL_MINUTES` | `180` | Wait between crawls; `0` disables scheduled crawls |
| `ATHENA_CRAWL_VIDEOS` | `false` | Also download lecture videos |
| `ATHENA_WEB_HOST` | `127.0.0.1` | Listen address of `athena web` |
| `ATHENA_WEB_PORT` | `8080` | Listen port of `athena web` |
| `ATHENA_MCP_TOKEN` 🔒 | – | Bearer token for `/mcp`, at least 32 characters. Without a valid token, every `/mcp` request gets `401` |
| `ATHENA_MCP_MAX_PAGES` | `20` | Maximum pages per `read_document` call |

### Live settings

The web app writes these through `live_config.save` into `ATHENA_ENV_FILE`; they apply
without a restart:

| Variable | Read again by |
|---|---|
| `ATHENA_ILIAS_USERNAME`, `ATHENA_ILIAS_PASSWORD`, `ATHENA_ILIAS_TOTP_SECRET`, `ATHENA_CRAWL_INTERVAL_MINUTES`, `ATHENA_CRAWL_VIDEOS` | the worker, before each crawl or job |
| `ATHENA_MCP_TOKEN` | the web process, on every `/mcp` request; the old token stops working at once |

- Writes are atomic (temporary file, then rename) with mode 600. The config directory
  must be writable by uid 1000.
- Values containing a line break or `${` are refused. The token can only be replaced by
  another token of at least 32 characters, never removed.
- Every change is logged in `events` (`config_changed`) with the key names; values only
  for the crawl interval and the videos flag.
- A real environment variable wins over the file. The web app shows such keys read-only
  and refuses to change them.

## Connector tools

The MCP server at `/mcp` has seven tools. All are read-only. Times are local
(`ATHENA_TIMEZONE`) with their UTC offset.

| Tool | Does |
|---|---|
| `search_documents(query, module?, limit?, include_submissions?)` | Full-text search; returns pages with snippet, `chapter` and further matching pages of the same file |
| `read_document(file_id, first_page?, last_page?)` | Page texts, at most `ATHENA_MCP_MAX_PAGES` per call, with a note on how to continue |
| `view_page(file_id, page)` | One PDF page as an image, for what the text misses: diagrams, negation bars, handwriting, scans |
| `outline(file_id)` | Chapters with page ranges from the PDF's bookmarks |
| `list_modules()` | Modules with ILIAS refs, file count, open sheets, plus crawl health |
| `list_files(module, path_contains?)` | Documents of a module, newest first, at most 500 |
| `open_assignments()` | Open exercise sheets with deadline, plus crawl health |

`module` is a module key; `search_documents` also accepts part of a module name. Unknown
modules or file ids return an error that names the valid ones.

**Crawl health** (`crawl` in `list_modules` and `open_assignments`): `last_success_at`,
`last_error`, `enabled`, and `stale`. Data is stale when no crawl has succeeded yet, the
last successful crawl is older than two intervals (three while a crawl runs), the last
crawl failed, or the worker has sent no heartbeat for 5 minutes. With crawling disabled, data is never stale.

## CLI

Run inside the worker container (`sudo docker exec -it olymp-athena_worker_1 athena …`) or
locally with `uv run athena …`.

| Command | Does |
|---|---|
| `athena run` | Default. Migrate, then crawl every interval and run jobs |
| `athena migrate` | Apply database migrations |
| `athena modules list` | List modules with ILIAS refs, files and sheets |
| `athena modules add KEY REF... [--name NAME]` | Add a module with one or more ILIAS course refs |
| `athena modules remove KEY [--yes]` | Remove a module with its data and download folder |
| `athena crawl [--module KEY] [--index-only]` | One crawl, index and extract cycle |
| `athena extract [--force]` | Extract text from new or changed files (`--force`: all) |
| `athena search QUERY [--module M] [--limit N]` | Full-text search |
| `athena web` | Serve the web app, the connector and `/health` |
| `athena health worker` | Exit 0 if the worker sent a heartbeat within 5 minutes |

Module keys: lowercase letters, digits, `-` and `_`, starting with a letter or digit, at
most 64 characters.

## HTTP endpoints

`athena web` serves everything on one port.

| Path | Auth | Does |
|---|---|---|
| `/mcp` | bearer token | MCP connector (Streamable HTTP, stateless, JSON). Every path starting with `/mcp` needs the token |
| `/health` | none | `{"status": "ok"}` |
| `/` and all other paths | none (Umbrel login in front) | Web app; never public |

Web app pages: `/` (overview), `/semester`, `/modules` (with `/modules/<key>/exams` for uploaded past exams), `/settings`, and below settings
`/ilias`, `/connector` and `/unreadable` (documents without readable text). Writes are POST forms with a same-origin check and a signed CSRF token; each
change is logged in `events` with source `web`. `/files/<id>` serves an indexed file
from `ATHENA_DATA_DIR`.
