# athena configuration

Settings come from environment variables with the prefix `ATHENA_`. They are read from,
in increasing priority:

1. `.env` in the working directory,
2. the file named by `ATHENA_ENV_FILE` (e.g. a secrets file on the server),
3. real environment variables.

Empty values (`KEY=`, as in `.env.example`) count as not set.

Secrets are marked 🔒. Never commit them; keep a copy in a password manager.

## General

| Variable | Default | Description |
|---|---|---|
| `ATHENA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `ATHENA_LOG_JSON` | `true` | JSON logs (containers); `false` for readable console output |
| `ATHENA_ENV_FILE` | – | Extra env file to read, e.g. `/data/config/athena.env` |
| `ATHENA_TIMEZONE` | `Europe/Berlin` | Timezone for times in the semester files |
| `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` | `14` | Sheets without a known deadline count as open for this many days after they appeared |
| `ATHENA_HEALTHCHECK_URL` | – | URL the worker requests (GET) after every successful crawl, e.g. a healthchecks.io ping URL, so an outside service notices when athena stops ([operations.md](operations.md#health-checks)) |

## Storage

| Variable | Default | Description |
|---|---|---|
| `ATHENA_DATABASE_URL` | `postgresql+asyncpg://athena:athena@localhost:5432/athena` | Postgres connection (driver must be `asyncpg`) |
| `ATHENA_DATA_DIR` | `/data/files` | Downloaded documents: `<data_dir>/<semester>/<module>/…`. Relative paths (e.g. `data`) are relative to the directory athena is started in |
| `ATHENA_SEMESTERS_DIR` | `/config/semesters` | Semester YAML files ([semester-files.md](semester-files.md)) |

## ILIAS crawler

| Variable | Default | Description |
|---|---|---|
| `ATHENA_ILIAS_USERNAME` | – | KIT account (`uxxxx`). Without it the worker only indexes local files |
| `ATHENA_ILIAS_PASSWORD` 🔒 | – | KIT password |
| `ATHENA_ILIAS_TOTP_SECRET` 🔒 | – | Base32 secret of an authenticator token (the key behind the QR code, **not** a 6-digit code). Ideally a token created only for athena |
| `ATHENA_CRAWL_INTERVAL_MINUTES` | `180` | Worker crawl interval; `0` disables crawling |
| `ATHENA_CRAWL_VIDEOS` | `false` | Also download lecture videos (large) |

## MCP connector

| Variable | Default | Description |
|---|---|---|
| `ATHENA_MCP_TOKEN` 🔒 | – | Bearer token Claude must send. Required unless `ATHENA_MCP_HOST` is a localhost address. Generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ATHENA_MCP_HOST` | `0.0.0.0` | Listen address |
| `ATHENA_MCP_PORT` | `8080` | Listen port |
| `ATHENA_MCP_MAX_PAGES` | `20` | Maximum pages per `read_document` call |

## Status page

| Variable | Default | Description |
|---|---|---|
| `ATHENA_STATUS_HOST` | `127.0.0.1` | Listen address of the status page. It has no authentication: never expose it publicly ([status-page.md](status-page.md#access)) |
| `ATHENA_STATUS_PORT` | `8081` | Listen port |

## Telegram bot

| Variable | Default | Description |
|---|---|---|
| `ATHENA_TELEGRAM_BOT_TOKEN` 🔒 | – | Bot token from @BotFather. Also used by the worker for problem alerts |
| `ATHENA_TELEGRAM_CHAT_ID` | – | The only chat the bot answers and writes to. Unset: `/start` replies with your chat id |
| `ATHENA_TELEGRAM_DAILY_TIME` | `07:30` | Local time (`ATHENA_TIMEZONE`) of the daily `/offen` message |
| `ATHENA_TELEGRAM_API_URL` | `https://api.telegram.org` | Bot API server; only changed for tests (fake Telegram) or a self-hosted Bot API server |

## Docker Compose

Read by Compose (from `.env` next to the compose files), not by athena itself.

| Variable | Default | Description |
|---|---|---|
| `COMPOSE_FILE` | `docker-compose.yml` | On the server: `docker-compose.yml:docker-compose.prod.yml` ([deployment.md](deployment.md)) |
| `ATHENA_VERSION` | – | Server: released image version (`X.Y.Z`); set by `scripts/deploy.sh` |
| `ATHENA_IMAGE` | `athena:local` | Local stack and E2E tests: image to run instead of building |
| `ATHENA_MCP_PUBLISH_PORT` | `8080` | Host port of the connector (`athena-mcp`), bound to `127.0.0.1`; change it when another app on the machine uses 8080 |
| `ATHENA_STATUS_PUBLISH_PORT` | `8081` | Host port of the status page (`athena-status`), bound to `127.0.0.1` |

## Tests only

| Variable | Description |
|---|---|
| `ATHENA_TEST_DATABASE_URL` | Database for the test suite. **Wiped on every test run.** Without it, DB tests are skipped |
