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
| `ATHENA_TIMEZONE` | `Europe/Berlin` | Local timezone: interprets dates on ILIAS pages (`Heute, 23:59`, deadlines without an offset); the connector and the status page show times in it, with their UTC offset |
| `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` | `14` | Sheets without an ILIAS deadline ("deadline unknown") count as open for this many days after they appeared (≥ 0) |
| `ATHENA_HEALTHCHECK_URL` | – | URL the worker requests (GET) after every successful crawl, e.g. a healthchecks.io ping URL, so an outside service notices when athena stops ([operations.md](operations.md#health-checks)) |

## Storage

| Variable | Default | Description |
|---|---|---|
| `ATHENA_DATABASE_URL` | `postgresql+asyncpg://athena:athena@localhost:5432/athena` | Postgres connection (driver must be `asyncpg`) |
| `ATHENA_DATA_DIR` | `/data/files` | Downloaded documents: `<data_dir>/<module>/…` (modules: [operations.md](operations.md#modules)). Relative paths (e.g. `data`) are relative to the directory athena is started in |

## ILIAS crawler

| Variable | Default | Description |
|---|---|---|
| `ATHENA_ILIAS_USERNAME` | – | KIT account (`uxxxx`). Without it the worker only indexes local files |
| `ATHENA_ILIAS_PASSWORD` 🔒 | – | KIT password |
| `ATHENA_ILIAS_TOTP_SECRET` 🔒 | – | Base32 secret of an authenticator token (the key behind the QR code, **not** a 6-digit code). Ideally a token created only for athena |
| `ATHENA_CRAWL_INTERVAL_MINUTES` | `180` | Worker crawl interval; `0` disables crawling. The connector also reads it: data older than two intervals counts as [stale](connector.md#crawl-health) |
| `ATHENA_CRAWL_VIDEOS` | `false` | Also download lecture videos (large) |

## Web process

`athena web` serves the status page at `/`, the MCP connector at `/mcp` and `/health` on
one port ([status-page.md](status-page.md), [connector.md](connector.md)).

| Variable | Default | Description |
|---|---|---|
| `ATHENA_WEB_HOST` | `127.0.0.1` | Listen address. The status page at `/` has no authentication: never expose it publicly ([deployment.md](deployment.md#tailscale)) |
| `ATHENA_WEB_PORT` | `8080` | Listen port |
| `ATHENA_MCP_TOKEN` 🔒 | – | **Required**: `athena web` does not start without it, whatever `ATHENA_WEB_HOST` is (a proxy such as Tailscale Funnel connects from localhost). Bearer token Claude must send for `/mcp`; the scheme `Bearer` is case-insensitive. Generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ATHENA_MCP_MAX_PAGES` | `20` | Maximum pages per `read_document` call |

Renamed in 0.2.0 (old names are ignored): `ATHENA_WEB_HOST` and `ATHENA_WEB_PORT` replace
ATHENA_MCP_HOST/ATHENA_MCP_PORT and ATHENA_STATUS_HOST/ATHENA_STATUS_PORT.

## Docker Compose

Read by Compose (from `.env` next to the compose files), not by athena itself.

| Variable | Default | Description |
|---|---|---|
| `COMPOSE_FILE` | `docker-compose.yml` | On the server: `docker-compose.yml:docker-compose.prod.yml` ([deployment.md](deployment.md)) |
| `ATHENA_VERSION` | – | Server: released image version (`X.Y.Z`); set by `scripts/deploy.sh` |
| `ATHENA_IMAGE` | `athena:local` | Local stack and E2E tests: image to run instead of building |
| `ATHENA_WEB_PUBLISH_PORT` | `8080` | Host port of `athena-web` (status page and connector), bound to `127.0.0.1`; change it when another app on the machine uses 8080. Replaces ATHENA_MCP_PUBLISH_PORT and ATHENA_STATUS_PUBLISH_PORT (0.2.0) |

## Tests only

| Variable | Description |
|---|---|
| `ATHENA_TEST_DATABASE_URL` | Database for the test suite. **Wiped on every test run.** Without it, DB tests are skipped |
