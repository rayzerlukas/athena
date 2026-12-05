# Running athena

athena runs the same way on a laptop and on the server: two processes from one image
(worker; web: web app and connector) plus Postgres and the backup service.

## Option A: Docker Compose (recommended)

```bash
cp .env.example .env      # fill in ATHENA_ILIAS_* and ATHENA_MCP_TOKEN (else /mcp refuses all)
mkdir -p data             # downloads; must be writable by uid 1000 (the container user)
docker compose up -d --build
docker compose exec athena-worker athena modules add os 123456 --name Betriebssysteme
docker compose logs -f athena-worker
```

Services (`docker-compose.yml`):

| Service | Does |
|---|---|
| `postgres` | database (volume `postgres-data`) |
| `athena-worker` | `athena run`: migrate, crawl/index/extract every interval, run [jobs](#jobs) of the web process |
| `athena-web` | `athena web` on `127.0.0.1:8080` (`ATHENA_WEB_PUBLISH_PORT`): web app at `/` ([web-app.md](web-app.md)), connector at `/mcp` ([connector.md](connector.md)), `/health` |
| `athena-backup` | daily database backup into `./backups` ([below](#backups-and-restore)) |

Downloads go to `./data`. `.env` is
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
uv run python -m athena modules add os 123456     # see "Modules" below
uv run python -m athena run                      # worker (Ctrl+C to stop)
uv run python -m athena web                      # in a second terminal: web app on
                                                 # http://127.0.0.1:8080, connector at /mcp
```

## First start checklist

1. Add your modules with the `ref_id` of every ILIAS course ([below](#modules)).
2. Set `ATHENA_ILIAS_USERNAME`, `ATHENA_ILIAS_PASSWORD`, `ATHENA_ILIAS_TOTP_SECRET`.
3. Test one course: `uv run python -m athena crawl --module <key>`.
4. Check the result: `uv run python -m athena search "<a word from the slides>"`.
5. Set `ATHENA_MCP_TOKEN` (without it `/mcp` refuses every request; the web app's page
   "Connector" can generate it when `ATHENA_ENV_FILE` is set), start `athena web` and try
   the connector with Claude Code ([connector.md](connector.md)).
6. Open the web app at <http://127.0.0.1:8080> and check the last crawl
   ([web-app.md](web-app.md)).

## Modules

athena knows **modules only**, no semesters ([decisions.md](../decisions.md#modules-only-managed-in-the-database)).
A module is a key (`os`), a name and one or more ILIAS course refs (the `ref_id` in the
course URL, `…ref_id=123456…`). They live in the database and are managed in the web app
([web-app.md](web-app.md#modules), page "Module") or with the CLI, with the same rules:

```bash
athena modules list
athena modules add os 123456 --name Betriebssysteme      # name defaults to the key
athena modules add ti 234567 234568 --name "Technische Informatik"   # several courses
athena modules remove os                                 # asks first; --yes skips that
```

- **Keys**: lowercase letters, digits, `-` and `_`, starting with a letter or digit (at
  most 64 characters). The key is the module's folder: files land in
  `<data_dir>/<key>/…`; with several courses each gets a subfolder named by its ref
  (`<data_dir>/ti/234567/…`).
- **Add**: the next crawl downloads the module ("Jetzt crawlen" on the dashboard to crawl
  right away).
  A key can't be added twice; remove it first to change its refs.
- **Remove**: deletes the module's files, pages, outline and sheets from the database and
  its download folder (and PFERD's saved pages of its courses), after a confirmation.
  Events stay as a log. Without a terminal (e.g. `docker compose exec -T`, or
  `docker exec` without `-it`) athena doesn't wait for an answer and counts it as "no":
  use `--yes` there. The folder must be a real folder named after the key; a symlink is
  refused (remove it by hand). A folder that can't be deleted is reported
  (`could not delete …`): delete it by hand.
- **Remove while the worker is idle** (the web app shows "crawlt gerade" during a
  crawl), or restart the worker afterwards (`docker compose restart athena-worker`): a
  crawl that is running may still write the removed module's files.
- **New semester**: remove the old modules, add the new ones.

In Docker: `docker compose exec athena-worker athena modules …` (on Umbrel:
`docker exec -it <worker container> athena modules …`).

## CLI reference

| Command | Does |
|---|---|
| `athena run` | default; migrate, then crawl periodically and run [jobs](#jobs) until SIGTERM/Ctrl+C |
| `athena migrate` | apply database migrations |
| `athena modules list` | list the modules with their ILIAS refs, files and sheets |
| `athena modules add KEY REF... [--name NAME]` | add a module ([modules](#modules)) |
| `athena modules remove KEY [--yes]` | remove a module with its data and downloads |
| `athena crawl [--module KEY] [--index-only]` | one crawl → index → extract cycle |
| `athena extract [--force]` | extract text from new/changed files (or all) |
| `athena search QUERY [--module M] [--limit N]` | full-text search from the terminal |
| `athena web` | serve the web app at `/`, the MCP connector at `/mcp` and `/health` |
| `athena health worker` | exit 0 if the worker beat within 5 minutes (container health check) |

Run them as `uv run athena …` (or `uv run python -m athena …`) locally or
`docker compose exec athena-worker athena …` in Docker.

## Jobs

The web process asks the worker to do things through the database (`jobs` table,
[data-model.md](data-model.md)); it never contacts ILIAS itself (`src/athena/jobs.py`,
`src/athena/worker.py`):

| Kind | Does |
|---|---|
| `crawl` | crawl now: download, index, extract, like a scheduled crawl. It is recorded as a crawl (web app, crawl health, `ATHENA_HEALTHCHECK_URL`), and the next scheduled crawl follows one interval after it |
| `test_login` | log in to ILIAS once with the current credentials (PFERD's Shibboleth login with the TOTP code, then a check that ILIAS shows a logged-in page); nothing is downloaded. The result says in plain words what failed: wrong password or TOTP code, TOTP secret invalid or missing, ILIAS unreachable |

How the worker runs them:

- one thing at a time: jobs and scheduled crawls never run in parallel; queued jobs go
  first, oldest first (`SELECT … FOR UPDATE SKIP LOCKED`);
- an idle worker looks for new jobs every 5 seconds, so a job starts within seconds, not
  at the next crawl; with crawling disabled (`ATHENA_CRAWL_INTERVAL_MINUTES=0`) it still
  runs jobs;
- before each job or crawl it re-reads the [live settings](configuration.md#live-settings),
  so new credentials apply to the very next login;
- a job goes `queued` → `running` (with its current step in `progress`: `download`,
  `index`, `extract`, `deadlines`, `login`) → `done` or `failed` (with `error` in plain
  German, never a secret). A `crawl` job's `result` holds the same data as its `crawl`
  event; when it succeeded without anything from ILIAS it adds `note`:
  `no_credentials` (no ILIAS login set) or `no_modules`. A `test_login` job's `result`
  is `{"ok": …, "message": …}`;
- requesting a job while one of the same kind is still queued returns that one (a double
  click queues one crawl);
- a job left `running` by a worker that died (restart, crash) is marked failed when the
  worker starts again. If the database is briefly unreachable when a job ends, the
  worker keeps its outcome and stores it as soon as the database is back (and once more
  when it stops), before it starts the next job;
- while the database is unreachable, the worker logs that once (not on every poll) and
  again when it is back.

The web app queues a `crawl` job with "Jetzt crawlen" ([web-app.md](web-app.md#dashboard))
and a `test_login` job with "Login testen" ([web-app.md](web-app.md#ilias-login)); by hand:
`docker compose exec athena-backup psql -c "INSERT INTO jobs (kind, state) VALUES ('crawl', 'queued')"`.

## Health checks

The worker writes a heartbeat into the database every minute (`heartbeats` table,
[data-model.md](data-model.md)). `athena health worker` exits 0 if the heartbeat is
younger than 5 minutes; Compose uses it as the container health check, so `docker compose ps` shows a hanging worker as `unhealthy` even though its
container still runs. `athena-web` answers `/health`; Compose uses it as that container's
health check.

On top of that:
- the web app shows the heartbeat and the next planned crawl
  ([web-app.md](web-app.md));
- with `ATHENA_HEALTHCHECK_URL` set (e.g. a healthchecks.io ping URL), the worker
  requests it after every successful crawl, so an outside service notices when the
  whole server is down.

## Backups and restore

The database holds what a crawl can't recreate: the modules, submitted sheets and the
event log. Downloads (`./data`) can be crawled again.

The `athena-backup` service (image `postgres:17-alpine`, script
`backup/backup.sh`) runs `pg_dump` when it starts and then every 24 hours:

- files: `./backups/athena-YYYY-MM-DD.dump` (custom format; a second backup on the
  same day replaces that day's file), owned by root;
- kept: every backup of the last 7 days and the Sunday backups of the last 5 weeks;
- each run is recorded as the `backup` heartbeat: the web app shows it and warns when
  a backup failed or the last successful one is older than 26 hours.

Backup by hand: `docker compose exec athena-backup sh /backup/backup.sh once`.

**Copy `./backups` off the server** (Umbrel backup, external disk, another machine): a
backup on the same disk doesn't survive a broken disk.

### Restore

```bash
docker compose stop athena-worker athena-web
docker compose exec athena-backup sh -c \
  'pg_restore --clean --if-exists --no-owner --dbname=athena /backups/athena-2026-11-10.dump'
docker compose start athena-worker athena-web
```

`--clean` replaces the current contents. To look at a backup without touching the live
database, restore into a new one (`createdb athena_restore`, then
`--dbname=athena_restore`). The E2E tests restore a fresh backup into an empty database
and compare it with the original.

## Logs

JSON lines in containers (`ATHENA_LOG_JSON=true`), readable output locally. Useful
events: `files indexed` (with new files), `text extracted`, warnings for failed
extraction, files without text, directories that belong to no module, and failed crawls.
PFERD prints its own progress and a summary of added/changed files.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `ILIAS rejected the username or password` | Check `ATHENA_ILIAS_USERNAME` / `_PASSWORD`; log in once in the browser |
| `ILIAS rejected the TOTP code` | Wrong secret, or the machine's clock is off (TOTP needs correct time) |
| `ILIAS asks for a TOTP code, but ATHENA_ILIAS_TOTP_SECRET is not set` | Set the TOTP secret; KIT requires two-factor login for this account |
| `ILIAS Shibboleth entitlements changed` | Log in once in the browser and accept the consent screen |
| `athena-worker` is `unhealthy` | No heartbeat for 5 minutes: `docker compose logs athena-worker`; a hanging worker is restarted with `docker compose restart athena-worker` |
| `ILIAS credentials not set, skipping download` | Credentials missing; the worker still indexes local files |
| `directory does not belong to a module` | A folder in the data dir has no module with that key (`athena modules list`); delete it, or add the module. After the upgrade to modules without semesters (#72) the old `<data_dir>/<semester>/` folders show up here: delete them, the next crawl downloads into `<data_dir>/<module>/` |
| `saved pages of an unknown crawler, ignored` | `.pferd-pages/<crawler>/` holds pages of a crawler that belongs to no module (a removed module, or crawler names from before #72 such as `ws25-os`): delete that folder. After the upgrade to #72, delete the whole `<data_dir>/.pferd-pages/`; the next crawl saves the pages again |
| `no text found (scanned document?)` | PDF contains images only; not searchable until OCR exists |
| Connector returns 401 | Missing/wrong `Authorization: Bearer` header in the client |
| `no connector token (ATHENA_MCP_TOKEN) is set` or `… is shorter than 32 characters` at the start of `athena web`, connector always 401 | generate a token in the web app (page "Connector") or set `ATHENA_MCP_TOKEN` to at least 32 characters; until then `/mcp` refuses every request |
| Permission denied writing `/data/files` | Host directory not writable by uid 1000: `sudo chown 1000:1000 data` |
| Open sheets have no deadlines | Deadlines come only from ILIAS ([sheet deadlines](ilias-crawler.md#sheet-deadlines)): the exercise assignment has none, or its title names no sheet number (warning `ILIAS assignment without a sheet number`); `.pferd-pages/` shows what ILIAS delivered |
