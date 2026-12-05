# Status page

A read-only page in the browser that shows at a glance whether athena is working and
what is due. It is the page the Umbrel app will open to.

## What it shows

| Section | Content |
|---|---|
| header | current semester, date, version (`APP_VERSION`) |
| search | full-text search like `search_documents` ([search.md](search.md)); each hit links to the PDF at its page (`/files/<id>#page=<n>`) and names the chapter if the PDF has bookmarks |
| Offen | **all** [open sheets](connector.md#open-sheets) (sheets without an ILIAS deadline as "Abgabe unbekannt"), exam registration deadlines and exams within 14 days |
| Prozesse | worker: running (with heartbeat age) or not responding; whether the worker crawls right now, else its next planned crawl; last database backup (ok, failed, overdue, not set up) |
| Letzter Crawl | time, result (`ok`, `ILIAS-Download fehlgeschlagen`, `Fehler (<exception>)`), new and changed files, extracted texts; "ohne ILIAS-Download" when no credentials are set |
| Dokumente | number of documents, documents with extraction errors and documents without text (scans), up to 20 each |

The page texts are German. There is no JavaScript; the page is
server-rendered and reloaded by the browser.

The last crawl is the newest `events` row with action `crawl`, which the worker writes after
every cycle ([data-model.md](data-model.md)). Manual `athena crawl` runs are not recorded.
The document problems are the current state of the `files` table, not only those of the last crawl.

## Running it

| How | Command | Address |
|---|---|---|
| Docker Compose | service `athena-status` (starts with `docker compose up -d`) | <http://127.0.0.1:8081> |
| uv | `uv run python -m athena status` | <http://127.0.0.1:8081> |

Settings: `ATHENA_STATUS_HOST` and `ATHENA_STATUS_PORT` ([configuration.md](configuration.md#status-page)).
The page reads the semester files on each request, so edits show up without a restart.
`/health` returns `{"status": "ok"}` for health checks.

## Access

The status page has **no authentication**. Keep it off the internet:

- It is a separate process on its own port (8081). The Tailscale Funnel exposes only the
  connector port 8080 ([connector.md](connector.md#making-it-reachable-tailscale-funnel)),
  and the connector serves neither the page nor `/files`.
- Compose publishes it on `127.0.0.1` only; the default `ATHENA_STATUS_HOST` is `127.0.0.1`.
- To open it from your phone or laptop, use your tailnet, not Funnel:
  `tailscale serve --bg --https=8443 8081` makes it reachable at
  `https://<machine>.<tailnet>.ts.net:8443` for devices in your tailnet only.
  **Never** run `tailscale funnel` for port 8081.

`/files/<id>` serves only files inside `ATHENA_DATA_DIR` that are in the file index. PDFs
open inline; other files are downloads, so nothing downloaded from ILIAS runs on the page.

The E2E tests check that the page renders the fixture data, that the connector port
serves neither the page nor files, and that `docker-compose.yml` publishes the page on
localhost only.
