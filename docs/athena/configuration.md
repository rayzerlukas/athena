# athena configuration

Settings come from environment variables with the prefix `ATHENA_`. They are read from,
in increasing priority:

1. `.env` in the working directory,
2. the file named by `ATHENA_ENV_FILE` (e.g. a secrets file on the server),
3. real environment variables.

Empty values (`KEY=`, as in `.env.example`) count as not set.

Most settings are read once at start. The [live settings](#live-settings) are read again
while athena runs, so the web app can change them without a restart.

Secrets are marked 🔒. Never commit them; keep a copy in a password manager.

## General

| Variable | Default | Description |
|---|---|---|
| `ATHENA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `ATHENA_LOG_JSON` | `true` | JSON logs (containers); `false` for readable console output |
| `ATHENA_ENV_FILE` | – | Extra env file to read, e.g. `/data/config/athena.env`; the web app writes the [live settings](#live-settings) into it |
| `ATHENA_TIMEZONE` | `Europe/Berlin` | Local timezone: interprets dates on ILIAS pages (`Heute, 23:59`, deadlines without an offset); the connector and the web app show times in it, with their UTC offset |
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
| `ATHENA_ILIAS_URL` | `https://ilias.studium.kit.edu` | ILIAS the login test (`test_login` job, [operations.md](operations.md#jobs)) talks to. Only for tests against a fake ILIAS; crawls always use KIT's ILIAS |
| `ATHENA_CRAWL_INTERVAL_MINUTES` | `180` | Worker crawl interval; `0` disables crawling. The connector also reads it: data older than two intervals counts as [stale](connector.md#crawl-health) |
| `ATHENA_CRAWL_VIDEOS` | `false` | Also download lecture videos (large) |

## Web process

`athena web` serves the web app at `/`, the MCP connector at `/mcp` and `/health` on
one port ([web-app.md](web-app.md), [connector.md](connector.md)).

| Variable | Default | Description |
|---|---|---|
| `ATHENA_WEB_HOST` | `127.0.0.1` | Listen address. The web app at `/` has no authentication: never expose it publicly ([deployment.md](deployment.md#tailscale)) |
| `ATHENA_WEB_PORT` | `8080` | Listen port |
| `ATHENA_MCP_TOKEN` 🔒 | – | Bearer token Claude must send for `/mcp`; the scheme `Bearer` is case-insensitive. **At least 32 characters**; a shorter (or blank) one counts as no token. **Without it every `/mcp` request is refused** (401), whatever `ATHENA_WEB_HOST` is (a proxy such as Tailscale Funnel connects from localhost); `athena web` still starts and logs a warning, so the web app can generate one (page "Connector", [web-app.md](web-app.md#connector)). Or generate it with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `ATHENA_MCP_MAX_PAGES` | `20` | Maximum pages per `read_document` call |

Renamed in 0.2.0 (old names are ignored): `ATHENA_WEB_HOST` and `ATHENA_WEB_PORT` replace
ATHENA_MCP_HOST/ATHENA_MCP_PORT and ATHENA_STATUS_HOST/ATHENA_STATUS_PORT.

## Live settings

These settings are read again while athena runs (`src/athena/live_config.py`), so a change
in the env file applies without a restart:

| Variable | Read again by | When |
|---|---|---|
| `ATHENA_ILIAS_USERNAME`, `ATHENA_ILIAS_PASSWORD`, `ATHENA_ILIAS_TOTP_SECRET` | worker | before each crawl or [job](operations.md#jobs) |
| `ATHENA_CRAWL_INTERVAL_MINUTES`, `ATHENA_CRAWL_VIDEOS` | worker | before each crawl or job (a new interval counts from the end of the last crawl). The worker publishes the interval in its heartbeat, so the connector's [crawl health](connector.md#crawl-health) uses the new one too |
| `ATHENA_MCP_TOKEN` | web process | on every `/mcp` request (cached until `.env` or the env file changes); the old token stops working at once |

The web app writes them (page "Einstellungen" for the crawl interval, 0 to a week, and
videos, [web-app.md](web-app.md#settings); page "ILIAS-Login" for the KIT login,
[web-app.md](web-app.md#ilias-login); page "Connector" for the token,
[web-app.md](web-app.md#connector)) into the
file named by `ATHENA_ENV_FILE`, never into
the database, so secrets stay out of the daily database dumps
([decisions.md](../decisions.md)). It writes only through `live_config.save`, which
accepts the live settings above and nothing else (`env_file.update` needs an explicit
list of allowed keys). How it writes:

- atomically (a temporary file in the same directory, then a rename), so a reader never
  sees half a file. **The config directory itself** (e.g. `data/config`), not only the
  file, must be writable by the web process (uid 1000 in the containers); otherwise
  saving fails with a plain error naming the file. A symlinked env file is followed:
  its target is replaced, the link stays;
- with mode 600; reading a file that others can read tightens it to 600;
- comments, blank lines and other keys stay as they are; a changed key keeps its line, a
  new one is appended;
- values in single quotes (`KEY='value'`), so `$`, `#`, spaces and quotes in passwords
  stay literal. Values with line breaks or `${` are refused: python-dotenv, which reads
  the file, would expand `${…}` even in single quotes;
- `ATHENA_MCP_TOKEN` can only be replaced by a new token of at least 32 characters
  (`secrets.token_urlsafe(32)` gives 43); removing or emptying it is refused, since it
  would lock Claude out;
- every change is logged in `events` (source `web`, action `config_changed`) with the
  names of the changed keys; values only for the crawl interval and the videos flag,
  never secrets or the KIT account. The event is written after the file; if the
  database is down, the change still applies and only its log entry is missing (logged
  as an error).

**Precedence still holds:** a real environment variable wins over the files. A key set in
Compose's `environment:` (or `env_file:`) can't be changed by the web app; it refuses
such a change instead of writing a value that would have no effect, and shows such keys
read-only (secrets only as "gesetzt"). Keep the live
settings out of the Compose environment if they should be changed in the web app.
Everything else (database, data directory, ports, …) still needs a restart.

## Docker Compose

Read by Compose (from `.env` next to the compose files), not by athena itself.

| Variable | Default | Description |
|---|---|---|
| `COMPOSE_FILE` | `docker-compose.yml` | On the server: `docker-compose.yml:docker-compose.prod.yml` ([deployment.md](deployment.md)) |
| `ATHENA_VERSION` | – | Server: released image version (`X.Y.Z`); set by `scripts/deploy.sh` |
| `ATHENA_IMAGE` | `athena:local` | Local stack and E2E tests: image to run instead of building |
| `ATHENA_WEB_PUBLISH_PORT` | `8080` | Host port of `athena-web` (web app and connector), bound to `127.0.0.1`; change it when another app on the machine uses 8080. Replaces ATHENA_MCP_PUBLISH_PORT and ATHENA_STATUS_PUBLISH_PORT (0.2.0) |

## Tests only

| Variable | Description |
|---|---|
| `ATHENA_TEST_DATABASE_URL` | Database for the test suite. **Wiped on every test run.** Without it, DB tests are skipped |
