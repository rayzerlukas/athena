# Status page

A read-only page in the browser that shows at a glance whether athena is working and
what is due. It is the page the Umbrel app will open to.

## What it shows

| Section | Content |
|---|---|
| header | date, version (`APP_VERSION`) |
| search | full-text search like `search_documents` ([search.md](search.md)); each hit links to the PDF at its page (`/files/<id>#page=<n>`) and names the chapter if the PDF has bookmarks |
| Offen | **all** [open sheets](connector.md#open-sheets) (sheets without an ILIAS deadline as "Abgabe unbekannt") |
| Prozesse | worker: running (with heartbeat age) or not responding; whether the worker crawls right now, else its next planned crawl; last database backup (ok, failed, overdue, not set up) |
| Letzter Crawl | time, result (`ok`, `ILIAS-Download fehlgeschlagen`, `Fehler (<exception>)`), new and changed files, extracted texts; "ohne ILIAS-Download" when no credentials are set |
| Dokumente | number of documents, documents with extraction errors and documents without text (scans), up to 20 each |

The page texts are German. There is no JavaScript; the page is
server-rendered and reloaded by the browser.

The last crawl is the newest `events` row with action `crawl`, which the worker writes after
every cycle ([data-model.md](data-model.md)). Manual `athena crawl` runs are not recorded.
The document problems are the current state of the `files` table, not only those of the last crawl.

## Running it

The status page is served at `/` by the web process `athena web`, which also serves the
[connector](connector.md) at `/mcp` and `/health`.

| How | Command | Address |
|---|---|---|
| Docker Compose | service `athena-web` (starts with `docker compose up -d`) | <http://127.0.0.1:8080> |
| uv | `uv run python -m athena web` | <http://127.0.0.1:8080> |

Settings: `ATHENA_WEB_HOST` and `ATHENA_WEB_PORT` ([configuration.md](configuration.md#web-process)).
The page reads the database on each request, so new modules and sheets show up without a restart.
`/health` returns `{"status": "ok"}` for health checks.

## Access

The status page has **no authentication**. Keep it off the internet:

- It shares the port with the connector, so never expose the whole port. Tailscale Funnel
  gets only the path `/mcp` (`tailscale funnel --bg --set-path /mcp …`); the page is
  served to your tailnet on another port (`tailscale serve --bg --https=8443 …`), see
  [deployment.md](deployment.md#tailscale).
- Compose publishes the port on `127.0.0.1` only; the default `ATHENA_WEB_HOST` is
  `127.0.0.1`.
- On the Umbrel, the page is behind the Umbrel login; only `/mcp*` is whitelisted.
- Every path starting with `/mcp` goes to the connector and needs the token, so an
  `/mcp*` whitelist or Funnel path never reaches the page or `/files`.

`/files/<id>` serves only files inside `ATHENA_DATA_DIR` that are in the file index. PDFs
open inline; other files are downloads, so nothing downloaded from ILIAS runs on the page.

The E2E tests check that the page renders the fixture data, that `/mcp` needs the token
while `/` and `/health` don't, and that `docker-compose.yml` publishes the port on
localhost only.
