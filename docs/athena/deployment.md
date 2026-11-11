# Deployment on the server

athena runs on the home server (Umbrel, or any Linux machine with Docker) from **released
images** (`ghcr.io/rayzerlukas/athena:X.Y.Z`), never from a local build. The same
`docker-compose.yml` as locally is used, plus `docker-compose.prod.yml`, which swaps the
local build for the release image. Packaging as an Umbrel app is prepared in the public app store
[`rayzerlukas/olymp`](https://github.com/rayzerlukas/olymp) (`olymp-athena`, #47) and still
needs testing on the device; until then athena runs next to umbrelOS via SSH and Docker
Compose. The image also contains the backup script (`/opt/athena/backup/backup.sh`), which
the Umbrel app runs in its backup service.

```
server: ~/athena  (git checkout of the release tag vX.Y.Z)
  .env               secrets and settings (chmod 600), COMPOSE_FILE, ATHENA_VERSION
  semesters/         your semester file(s)
  data/              downloads (uid 1000)
  backups/           daily database backups → copy them off the server
```

## Prerequisites

- Docker with the Compose plugin (`docker compose version`); umbrelOS has both.
- Tailscale on the server, with Funnel allowed for this device in the tailnet policy.
- Read access to the repository (a read-only deploy key, or a fine-grained token with
  *Contents: read*) and to its images: GHCR images of a private repository are private.
  Create a classic token with only `read:packages` and log in once:
  ```bash
  docker login ghcr.io -u <github user>   # password: the read:packages token
  ```
- A released athena version (Actions → Release, see [development.md](../development.md#versioning-and-releases)).

## Install

```bash
git clone git@github.com:rayzerlukas/athena.git ~/athena && cd ~/athena
cp .env.example .env && chmod 600 .env
mkdir -p data backups && sudo chown 1000:1000 data
cp semesters/_example.yaml semesters/ws26.yaml   # then edit it
```

In `.env`:
- set `COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml` (uncomment the line), so
  every `docker compose` command uses the release images;
- fill in the secrets: `ATHENA_ILIAS_*`, `ATHENA_MCP_TOKEN`, `ATHENA_TELEGRAM_BOT_TOKEN`
  ([configuration.md](configuration.md));
- leave `ATHENA_DATABASE_URL`, `ATHENA_SEMESTERS_DIR` and `ATHENA_DATA_DIR` as they are:
  Compose sets them for the containers and its values win over `.env`;
- `ATHENA_LOG_JSON=true`.

Then deploy the release:

```bash
scripts/deploy.sh 0.1.0
```

## First start checklist

1. `docker compose ps`: all services `running`, worker and bot `healthy` after a minute.
2. `docker compose logs -f athena-worker`: login, crawl and `files indexed` without errors.
   The first crawl downloads everything and can take a while.
3. Status page: `tailscale serve --bg --https=8443 8081`, then open
   `https://<machine>.<tailnet>.ts.net:8443` on a device in your tailnet. Check
   "Prozesse", "Letzter Crawl" and "Backup" ([status-page.md](status-page.md)).
4. Telegram: if `ATHENA_TELEGRAM_CHAT_ID` is still empty, send `/start` to the bot, put
   the id into `.env` and run `docker compose up -d` ([telegram.md](telegram.md#setup)).
   Then `/offen`.
5. Connector: `tailscale funnel --bg 8080`, check
   `curl https://<machine>.<tailnet>.ts.net/health`, then add it in Claude
   ([connector.md](connector.md#adding-it-to-claude)).
6. Compare `/offen` with ILIAS for every module (deadlines from ILIAS were only tested
   against hand-made pages so far, #46).

Only port 8080 (connector, bearer token) goes behind Funnel. The status page has no
authentication and stays in the tailnet: never `tailscale funnel` port 8081. Compose
publishes both ports on `127.0.0.1` only; Postgres is not published at all. If another
app on the server already uses 8080 or 8081, set `ATHENA_MCP_PUBLISH_PORT` or
`ATHENA_STATUS_PUBLISH_PORT` in `.env` ([configuration.md](configuration.md#docker-compose))
and use those ports for `tailscale funnel` and `tailscale serve`.

## Update

```bash
cd ~/athena && scripts/deploy.sh 0.2.0
```

The script

1. backs up the database to `backups/athena-YYYY-MM-DD-pre-0.2.0.dump` (if the stack runs),
2. checks out the tag `v0.2.0` (compose files, backup script),
3. sets `ATHENA_VERSION=0.2.0` in `.env`, pulls the images and restarts what changed.

The worker applies database migrations when it starts. Read the release notes
(GitHub → Releases) before updating.

## Rollback

```bash
scripts/deploy.sh 0.1.0
```

If the newer version changed the database schema (a migration in its release notes),
the older version may not work with it. Then restore the backup taken before the update
([operations.md](operations.md#backups-and-restore)):

```bash
docker compose stop athena-worker athena-bot athena-mcp athena-status
docker compose exec athena-backup sh -c \
  'pg_restore --clean --if-exists --no-owner --dbname=athena /backups/athena-2026-11-11-pre-0.2.0.dump'
docker compose up -d
```

## Operations

- Health, alerts, logs and troubleshooting: [operations.md](operations.md).
- Backups: [operations.md](operations.md#backups-and-restore). Copy `backups/` off the
  server regularly (Umbrel backup, external disk).
- Change settings: edit `.env`, then `docker compose up -d` (recreates changed services).
- Change the semester file: the worker imports it when it starts, so restart it
  (`docker compose restart athena-worker`).

## Tests

`tests/scripts/test_scripts_compose.py` checks the server configuration: release images
only, no build, `127.0.0.1` ports, restart policies, health checks, backups.
`tests/scripts/test_scripts_deploy.py` checks the deploy script with fake `git` and
`docker` (backup first, tag checkout, `.env`, pull, up; stops on unknown versions and
missing tags). The services themselves are covered by the E2E tests
([quality.md](../quality.md)).
