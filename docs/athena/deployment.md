# Deployment on the server

athena runs on the home server (Umbrel, or any Linux machine with Docker) from **released
images** (`ghcr.io/rayzerlukas/athena:X.Y.Z`), never from a local build. The same
`docker-compose.yml` as locally is used, plus `docker-compose.prod.yml`, which swaps the
local build for the release image. This page describes that setup: athena runs next to
umbrelOS (or on any Docker host), managed over SSH with Docker Compose.

athena is also packaged as an Umbrel community app (`olymp-athena` in the public app
store [`rayzerlukas/olymp`](https://github.com/rayzerlukas/olymp)); that packaging is not
yet verified on a device. The image contains the backup script
(`/opt/athena/backup/backup.sh`), which the Umbrel app runs in its backup service.

```
server: ~/athena  (git checkout of the release tag vX.Y.Z)
  .env               secrets and settings (chmod 600), COMPOSE_FILE, ATHENA_VERSION
  data/              downloads (uid 1000)
  backups/           daily database backups → copy them off the server
```

## Prerequisites

- Docker with the Compose plugin (`docker compose version`); umbrelOS has both.
- Tailscale on the server, with Funnel allowed for this device in the tailnet policy.
- Read access to the repository (a read-only deploy key, or a fine-grained token with
  *Contents: read*) for the checkout. The images are public in GHCR, so pulling them needs
  no login ([decisions.md](../decisions.md#public-images-private-repository)).
- A released athena version (Actions → Release, see [development.md](../development.md#versioning-and-releases)).

## Install

```bash
git clone git@github.com:rayzerlukas/athena.git ~/athena && cd ~/athena
cp .env.example .env && chmod 600 .env
mkdir -p data backups && sudo chown 1000:1000 data
```

In `.env`:
- set `COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml` (uncomment the line), so
  every `docker compose` command uses the release images;
- fill in the secrets: `ATHENA_ILIAS_*` and `ATHENA_MCP_TOKEN` (generate it with
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`; without it `/mcp`
  refuses every request) ([configuration.md](configuration.md)). To enter them in the web
  app instead, set `ATHENA_ENV_FILE` to a file in a directory writable by uid 1000 and
  leave them out of `.env` ([configuration.md](configuration.md#live-settings));
- leave `ATHENA_DATABASE_URL` and `ATHENA_DATA_DIR` as they are:
  Compose sets them for the containers and its values win over `.env`;
- `ATHENA_LOG_JSON=true`.

Then deploy the release:

```bash
scripts/deploy.sh 0.3.0      # the release to run, without the leading v
```

Add your modules, one per course, with the `ref_id` from the ILIAS course URL
(`…ref_id=123456…`; several refs if a module has several ILIAS courses):

```bash
docker compose exec athena-worker athena modules add os 123456 --name Betriebssysteme
docker compose exec athena-worker athena modules add ti 234567 234568 --name "Technische Informatik"
docker compose exec athena-worker athena modules list
```

Modules can also be added in the web app (page "Module"). The next crawl (at the latest
after `ATHENA_CRAWL_INTERVAL_MINUTES`, or right away with "Jetzt crawlen" in the web app)
downloads them. More on modules: [operations.md](operations.md#modules).

## First start checklist

1. `docker compose ps`: all services `running`, the worker `healthy` after a minute.
2. `docker compose logs -f athena-worker`: login, crawl and `files indexed` without errors.
   The first crawl downloads everything and can take a while.
3. Tailscale: set up the two entry points as in [Tailscale](#tailscale), then open the
   web app at `https://<machine>.<tailnet>.ts.net:8443` on a device in your tailnet.
   No red banner at the top; check "Letzter Crawl" and "Prozesse" (worker and backup)
   ([web-app.md](web-app.md#dashboard)). If it shows the setup checklist, follow it
   (ILIAS login with "Login testen", modules, connector token).
4. Connector: check `curl -i https://<machine>.<tailnet>.ts.net/mcp` (from anywhere:
   `401`) and `curl -i https://<machine>.<tailnet>.ts.net/` (`404`, the web app is not
   public), then add it in Claude ([connector.md](connector.md#adding-it-to-claude)).
5. Ask Claude "Was ist offen?" and compare with ILIAS for every module: the deadline
   parser is not yet verified against real KIT ILIAS pages
   ([sheet deadlines](ilias-crawler.md#sheet-deadlines)).

## Tailscale

`athena-web` serves everything on one port (`127.0.0.1:8080`): the web app at `/`
(**no authentication**), the connector at `/mcp` (bearer token) and `/health`. Claude
needs `/mcp` on the internet; the web app and `/files/…` must stay in your tailnet.

Funnel is switched on per HTTPS port, not per path: everything served on a funneled port is
public. So put **only `/mcp`** on the funneled port 443 and the web app on another port
that is served to the tailnet only:

```bash
# public (Funnel, port 443): only /mcp
tailscale funnel --bg --set-path /mcp http://127.0.0.1:8080/mcp
# tailnet only (serve, port 8443): the whole app, web app at /
tailscale serve --bg --https=8443 http://127.0.0.1:8080
tailscale funnel status   # 443 "Funnel on" with /mcp only; 8443 "tailnet only"
```

Tailscale strips the mount path and appends the rest to the target, so
`https://<machine>.<tailnet>.ts.net/mcp` reaches `http://127.0.0.1:8080/mcp` (and `/mcp/`
reaches `/mcp/`, which athena answers like `/mcp`). Paths other than `/mcp` on port 443
get a 404 from Tailscale and never reach athena.

Never:
- `tailscale funnel 8080` (or `--set-path /` on a funneled port): it publishes the web
  app and every downloaded file;
- add a `tailscale serve` path to port 443 while Funnel is on there: it becomes public too.

Check from a device **outside** your tailnet (e.g. a phone on mobile data):
`https://<machine>.<tailnet>.ts.net/` must not show the web app.

Compose publishes the port on `127.0.0.1` only; Postgres is not published at all. If another
app on the server already uses 8080, set `ATHENA_WEB_PUBLISH_PORT` in `.env`
([configuration.md](configuration.md#docker-compose)) and use that port in both commands.

As an Umbrel app (`olymp-athena`), the Umbrel's `app_proxy` sits in front of
`athena-web`: `/` is behind the Umbrel login and only `/mcp*` is whitelisted
(`PROXY_AUTH_WHITELIST`), protected by the bearer token.

## Update

```bash
cd ~/athena && scripts/deploy.sh X.Y.Z
```

The script

1. backs up the database to `backups/athena-YYYY-MM-DD-pre-X.Y.Z.dump` (if the stack runs),
2. checks out the tag `vX.Y.Z` (compose files, backup script),
3. sets `ATHENA_VERSION=X.Y.Z` in `.env`, pulls the images and restarts what changed.

The worker applies database migrations when it starts. Read the release notes
(GitHub → Releases) before updating.

## Rollback

Deploy the previous version the same way:

```bash
scripts/deploy.sh <previous X.Y.Z>
```

If the newer version changed the database schema (a migration in its release notes),
the older version may not work with it. Then restore the backup taken before the update
([operations.md](operations.md#backups-and-restore)):

```bash
docker compose stop athena-worker athena-web
docker compose exec athena-backup sh -c \
  'pg_restore --clean --if-exists --no-owner --dbname=athena /backups/athena-YYYY-MM-DD-pre-X.Y.Z.dump'
docker compose up -d
```

## Operations

- Health, logs and troubleshooting: [operations.md](operations.md).
- Backups: [operations.md](operations.md#backups-and-restore). Copy `backups/` off the
  server regularly (Umbrel backup, external disk).
- Change settings: edit `.env`, then `docker compose up -d` (recreates changed services).
  With `ATHENA_ENV_FILE`, the [live settings](configuration.md#live-settings) in that
  file apply without a restart.
- Change modules: [operations.md](operations.md#modules); no restart needed.

## Tests

`tests/scripts/test_scripts_compose.py` checks the server configuration: release images
only, no build, `127.0.0.1` ports, restart policies, health checks, backups.
`tests/scripts/test_scripts_deploy.py` checks the deploy script with fake `git` and
`docker` (backup first, tag checkout, `.env`, pull, up; stops on unknown versions and
missing tags). The services themselves are covered by the E2E tests
([quality.md](../quality.md)).
