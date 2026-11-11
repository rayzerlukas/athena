# Running athena

athena runs the same way on a laptop and on the server: four processes from one image
(worker, connector, status page, bot) plus Postgres.

## Option A: Docker Compose (recommended)

```bash
cp .env.example .env      # fill in ATHENA_ILIAS_* and ATHENA_MCP_TOKEN
mkdir -p data             # downloads; must be writable by uid 1000 (the container user)
docker compose up -d --build
docker compose logs -f athena-worker
```

Services (`docker-compose.yml`):

| Service | Does |
|---|---|
| `postgres` | database (volume `postgres-data`) |
| `athena-worker` | `athena run`: migrate, sync semesters, crawl/index/extract every interval |
| `athena-mcp` | `athena mcp`: connector on `127.0.0.1:8080` (`ATHENA_MCP_PUBLISH_PORT`) |
| `athena-status` | `athena status`: status page on `127.0.0.1:8081` (`ATHENA_STATUS_PUBLISH_PORT`, [status-page.md](status-page.md)) |
| `athena-bot` | `athena bot`: Telegram bot ([telegram.md](telegram.md)) |
| `athena-backup` | daily database backup into `./backups` ([below](#backups-and-restore)) |

Semester files are mounted from `semesters/`, downloads go to `./data`. `.env` is
optional for Compose (missing values use the defaults). Images are tagged
`athena:local`; set `ATHENA_IMAGE` to use another tag. On the server, released images
are used instead: [deployment.md](deployment.md).

The development database (`docker-compose.dev.yml`, project `athena-dev`) and this stack
use separate volumes. This stack's Compose project is named after the checkout directory
(`athena` for a fresh clone), and so is its volume (`athena_postgres-data`). A checkout
made before the repository was renamed is still called `olymp` and keeps using
`olymp_postgres-data`; to move it to a directory named `athena` without losing the
database, set `COMPOSE_PROJECT_NAME=olymp` in `.env`. The development database used the
project `olymp-dev` before the rename and starts empty under `athena-dev`
(`docker volume ls` shows all of them).

## Option B: directly with uv (development)

```bash
docker compose -f docker-compose.dev.yml up -d   # only Postgres
cp .env.example .env
uv run python -m athena run                      # worker (Ctrl+C to stop)
uv run python -m athena mcp                      # connector, in a second terminal
uv run python -m athena bot                      # Telegram bot, in a third terminal
uv run python -m athena status                   # status page on http://127.0.0.1:8081
```

## First start checklist

1. Create your semester file, e.g. `semesters/ws25.yaml`, with the `ilias_ref`
   of every course ([semester-files.md](semester-files.md)).
2. Set `ATHENA_ILIAS_USERNAME`, `ATHENA_ILIAS_PASSWORD`, `ATHENA_ILIAS_TOTP_SECRET`.
3. Test one course: `uv run python -m athena crawl --module <id>`.
4. Check the result: `uv run python -m athena search "<a word from the slides>"`.
5. Set `ATHENA_MCP_TOKEN`, start the connector and try it with Claude Code
   ([connector.md](connector.md)).
6. Create the Telegram bot and get your chat id ([telegram.md](telegram.md#setup)).
7. Open the status page at <http://127.0.0.1:8081> and check the last crawl
   ([status-page.md](status-page.md)).

## CLI reference

| Command | Does |
|---|---|
| `athena run` | default; migrate, sync, then crawl periodically until SIGTERM/Ctrl+C |
| `athena migrate` | apply database migrations |
| `athena sync-semesters` | import the semester YAML files |
| `athena crawl [--module ID] [--index-only]` | one crawl → index → extract cycle |
| `athena extract [--force]` | extract text from new/changed files (or all) |
| `athena search QUERY [--module M] [--limit N]` | full-text search from the terminal |
| `athena mcp` | serve the MCP connector |
| `athena health worker\|bot` | exit 0 if the process beat within 5 minutes (container health check) |
| `athena status` | serve the read-only status page ([status-page.md](status-page.md)) |
| `athena bot` | run the Telegram bot |

Run them as `uv run python -m athena …` locally or
`docker compose exec athena-worker python -m athena …` in Docker.

## Health checks

The worker and the bot write a heartbeat into the database every minute (`heartbeats`
table, [data-model.md](data-model.md)). `athena health worker` / `athena health bot`
exit 0 if the heartbeat is younger than 5 minutes; Compose uses them as container health
checks, so `docker compose ps` shows a hanging worker as `unhealthy` even though its
container still runs. The connector and the status page answer `/health`.

On top of that:
- the bot alerts in Telegram when the worker stops beating or no crawl finished for
  two crawl intervals ([telegram.md](telegram.md#problem-alerts));
- the status page shows both heartbeats and the next planned crawl
  ([status-page.md](status-page.md));
- with `ATHENA_HEALTHCHECK_URL` set (e.g. a healthchecks.io ping URL), the worker
  requests it after every successful crawl, so an outside service notices when the
  whole server is down.

## Backups and restore

The database holds what a crawl can't recreate: submitted sheets, points, deadline
sources and the event log. Downloads (`./data`) can be crawled again.

The `athena-backup` service (image `postgres:17-alpine`, script
`backup/backup.sh`) runs `pg_dump` when it starts and then every 24 hours:

- files: `./backups/athena-YYYY-MM-DD.dump` (custom format; a second backup on the
  same day replaces that day's file), owned by root;
- kept: every backup of the last 7 days and the Sunday backups of the last 5 weeks;
- each run is recorded as the `backup` heartbeat: the status page shows it, and the bot
  alerts when a backup fails or the last successful one is older than 26 hours
  ([telegram.md](telegram.md#problem-alerts)).

Backup by hand: `docker compose exec athena-backup sh /backup/backup.sh once`.

**Copy `./backups` off the server** (Umbrel backup, external disk, another machine): a
backup on the same disk doesn't survive a broken disk.

### Restore

```bash
docker compose stop athena-worker athena-bot athena-mcp athena-status
docker compose exec athena-backup sh -c \
  'pg_restore --clean --if-exists --no-owner --dbname=athena /backups/athena-2026-11-10.dump'
docker compose start athena-worker athena-bot athena-mcp athena-status
```

`--clean` replaces the current contents. To look at a backup without touching the live
database, restore into a new one (`createdb athena_restore`, then
`--dbname=athena_restore`). The E2E tests restore a fresh backup into an empty database
and compare it with the original.

## Logs

JSON lines in containers (`ATHENA_LOG_JSON=true`), readable output locally. Useful
events: `files indexed` (with new files), `text extracted`, warnings for failed
extraction, files without text, directories that match no module, and failed crawls.
PFERD prints its own progress and a summary of added/changed files.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `ILIAS rejected the username or password` | Check `ATHENA_ILIAS_USERNAME` / `_PASSWORD`; log in once in the browser |
| `ILIAS rejected the TOTP code` | Wrong secret, or the machine's clock is off (TOTP needs correct time) |
| `ILIAS Shibboleth entitlements changed` | Log in once in the browser and accept the consent screen |
| `athena-worker` is `unhealthy` | No heartbeat for 5 minutes: `docker compose logs athena-worker`; a hanging worker is restarted with `docker compose restart athena-worker` |
| `ILIAS credentials not set, skipping download` | Credentials missing; the worker still indexes local files |
| `directory does not match a module` | A folder in the data dir has no module with that id in the semester file |
| `no text found (scanned document?)` | PDF contains images only; not searchable until OCR exists |
| Connector returns 401 | Missing/wrong `Authorization: Bearer` header in the client |
| Connector refuses to start | `ATHENA_MCP_TOKEN` missing while listening on a non-local address |
| Permission denied writing `/data/files` | Host directory not writable by uid 1000: `sudo chown 1000:1000 data` |
| Bot doesn't answer | Wrong `ATHENA_TELEGRAM_CHAT_ID` (the bot ignores other chats), or the bot process isn't running |
| `/offen` shows no deadlines | No `release_weekday` in the module's `sheets` rhythm |
