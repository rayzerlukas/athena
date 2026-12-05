# Web app

athena's admin web app in the browser: is athena working, what is due, and the few
things to change by hand (modules, sheet marks, settings). It is the page the Umbrel app
opens to. There is no reading or learning UI here (no PDF viewer, no search): the
material is used through Claude and the [connector](connector.md) (#42).

The texts are German. Pages are server-rendered (Starlette + Jinja2 templates in
`src/athena/webapp/templates/`), styled with plain CSS in light and dark
(`prefers-color-scheme`) and work on a phone. There is no build step and no CDN; the one
small script (`static/app.js`) only refreshes a running crawl job, and the page works
without it.

## Pages

| Page | Path | Content |
|---|---|---|
| Übersicht | `/` | see [dashboard](#dashboard) |
| Module | `/modules` | the modules with their ILIAS refs, files and sheets; add a module; delete one ([modules](#modules)) |
| Blätter | `/sheets` | every exercise sheet by module with deadline and state; mark as submitted or not ([sheets](#sheets)) |
| Einstellungen | `/settings` | crawl interval, videos on/off ([settings](#settings)) |

Pages for the ILIAS login, the connector token and the first start follow (#89).

### Dashboard

From top to bottom:

- **Banner** (red, at the top, in plain words) when something needs attention:
  - the worker sends no heartbeat (`Worker läuft nicht`) or has not finished a crawl for
    two intervals (`Crawl hängt`), from `health.problem`;
  - the last crawl failed: the ILIAS download failed (e.g. login rejected, ILIAS
    unreachable) or the crawl stopped with an internal error (`Letzter Crawl
    fehlgeschlagen`); also with automatic crawling switched off;
  - crawls run, but the last successful one is too old (`Unterlagen veraltet`, the
    connector's crawl health, `health.crawl_health`);
  - a database backup failed or is overdue (`Backup`, `health.backup_problem`).

  Without problems the page says `Alles in Ordnung`.
- **Letzter Crawl**: time, result (`ok`, `ILIAS-Download fehlgeschlagen`,
  `Fehler (<exception>)`), new and changed files, extracted texts, "ohne ILIAS-Download"
  when nothing came from ILIAS, and the first 10 new files. The last crawl is the newest
  `events` row with action `crawl` ([data-model.md](data-model.md)); manual `athena crawl`
  runs are not recorded.
- **Jetzt crawlen**: queues a `crawl` job for the worker
  ([operations.md](operations.md#jobs)); the web process never contacts ILIAS. While the
  job waits or runs, the box shows its step (`Download aus ILIAS`, `Dateien erfassen`,
  `Text extrahieren`, `Abgabetermine übernehmen`) and the button is disabled; the page
  polls `/jobs/<id>` every 2 seconds (without JavaScript it reloads every 4 seconds) and
  reloads itself, without the message of the last form, when the job has finished. A job
  still waiting after 10 minutes stops the polling and says the worker doesn't take it
  ("Läuft er?"); the worker starts it once it runs again. After 10 minutes of a running
  job the script polls every 15 seconds, after errors it waits longer, and it stops when
  the job is gone (404). The result (counts, or the error in plain
  words; a note when there are no ILIAS credentials or no modules) stays for an hour. If
  the job can't be queued (database busy), the page says so (503).
- **Offene Blätter**: all [open sheets](connector.md#open-sheets) (without an ILIAS
  deadline as "Abgabe unbekannt"; due within a day in red), with a link to the sheets page.
- **Prozesse**: worker (running with heartbeat age, crawling now or the next planned
  crawl, or "automatisches Crawlen ist aus"; or not responding) and the last database
  backup (ok, failed, overdue, not set up).
- **Dokumente**: number of documents; documents without text (extracted, but no page has
  text: usually scans Claude can't read) and documents with an extraction error, as
  counts with up to 20 of each listed. Each links to the file. This is the current state
  of the `files` table, not only the last crawl.
- **Version** in the footer (`APP_VERSION`).

### Modules

The same functions as `athena modules` (`src/athena/modules.py`); the events
(`module_added`, `module_removed`) have source `web` instead of `manual`.

- **Add**: key (lowercase letters, digits, `-`, `_`; also the download folder), name
  (defaults to the key) and one or more ILIAS refs, separated by commas or spaces. A
  ref is the number after `ref_id=` in the course URL; the whole URL works too
  (`ref_id=…` or `goto.php?target=crs_…`). Invalid input is shown next to the field
  (400); the next crawl downloads the new module.
- **Delete**: a confirmation page names what goes: the number of files (with texts and
  outlines) and sheets (with deadlines and submission marks), and the download folder.
  It warns while the worker is crawling. Its form names the key again (`confirm`); a
  delete request without it is refused (400), so nothing is deleted without that page.
  A module whose folder is a symlink can't be
  deleted here (the page says why; remove it by hand). Folders that could not be deleted
  are reported after the deletion and named in the web process's log.

### Sheets

Every exercise sheet, by module: deadline and state (`offen`, `nicht abgegeben, Frist
vorbei`, `abgegeben (manuell)`, `in ILIAS abgegeben`), with a button to mark it as
submitted or not submitted (event `sheet_marked`, source `web`).

Who decides whether a sheet is submitted (`src/athena/submissions.py`):

1. **An ILIAS submission wins.** Every crawl marks each sheet with an own submission file
   (from the exercise's submission folder) as submitted, whatever was marked before.
   Such a sheet shows `in ILIAS abgegeben` and has no button; marking it as not submitted
   is refused (400), since the next crawl would undo it.
2. **A manual mark holds until then.** A sheet marked as submitted by hand stays so;
   crawls never reset it. A sheet marked as not submitted stays so until a crawl finds
   an ILIAS submission for it.

### Settings

- **Crawl interval** in minutes (0 switches automatic crawling off; "Jetzt crawlen"
  still works; at most a week) and **videos** on/off. They are written with
  `live_config.save` to the env file (`ATHENA_ENV_FILE`, a `config_changed` event with
  source `web`); the worker reads them before its next crawl, without a restart
  ([configuration.md](configuration.md#live-settings)). Saving unchanged values writes
  nothing, and the interval is only checked when it changes (a value outside the range
  set by hand in the env file doesn't block the videos switch).
- **In Compose festgelegt**: live settings set in the Compose `environment:` win over the
  env file, so they can't be changed here. They are listed read-only with an
  explanation, their fields are disabled; secrets (ILIAS login, connector token) only
  as "gesetzt".
- Without `ATHENA_ENV_FILE` nothing can be saved; the page says so.

The page never shows a secret value, nor does any other.

## Running it

The web app is served at `/` by the web process `athena web`, which also serves the
[connector](connector.md) at `/mcp` and `/health`.

| How | Command | Address |
|---|---|---|
| Docker Compose | service `athena-web` (starts with `docker compose up -d`) | <http://127.0.0.1:8080> |
| uv | `uv run python -m athena web` | <http://127.0.0.1:8080> |

Settings: `ATHENA_WEB_HOST` and `ATHENA_WEB_PORT` ([configuration.md](configuration.md#web-process)).
The pages read the database on each request, so new modules and sheets show up without a
restart. `/health` returns `{"status": "ok"}` for health checks.

| Path | Method | Does |
|---|---|---|
| `/` | GET | dashboard |
| `/crawl` | POST | queue a `crawl` job |
| `/jobs/<id>` | GET | the job box alone (polled by the dashboard) |
| `/modules` | GET, POST | list, add |
| `/modules/<key>/delete` | GET, POST | confirmation, delete |
| `/sheets` | GET | sheets |
| `/sheets/<id>` | POST | mark as submitted (`submitted=1`) or not (`0`) |
| `/settings` | GET, POST | show, save |
| `/files/<id>` | GET | a file from the index |
| `/static/…` | GET | `app.css`, `app.js` |
| `/health` | GET | health check |

## Access and security

The web app has **no login of its own**. It relies on what is in front of it and must
stay off the internet:

- On the Umbrel, it is behind the Umbrel login; only `/mcp*` is whitelisted.
- Elsewhere, reach it through your tailnet. It shares the port with the connector, so
  never expose the whole port: Tailscale Funnel gets only the path `/mcp`
  (`tailscale funnel --bg --set-path /mcp …`); the app is served to your tailnet on
  another port (`tailscale serve --bg --https=8443 …`), see
  [deployment.md](deployment.md#tailscale).
- Compose publishes the port on `127.0.0.1` only; the default `ATHENA_WEB_HOST` is
  `127.0.0.1`.
- Every path starting with `/mcp` goes to the connector and needs the token, so an
  `/mcp*` whitelist or Funnel path never reaches the web app or `/files`. No route of the
  web app is under `/mcp`.

**Writes** are POST forms only, answered with `303 See Other` (post/redirect/get), `400`
for invalid input and `403` when the CSRF check fails. Ids in paths are numbers up to
2³¹−1; anything else is `404` (`400` for marking a sheet). Each change is logged in `events`
with source `web` (`module_added`, `module_removed`, `sheet_marked`, `config_changed`,
`job_requested`). A logged-in browser could still be made to send a form by another
site, so every POST must pass two checks (`src/athena/webapp/csrf.py`):

1. **Same origin:** `Origin` (or, without it, `Referer`) must name the host the request
   was sent to: the `Host` header, or `X-Forwarded-Host` behind a proxy that rewrites
   `Host`. Requests with neither header are refused.
2. **Signed token:** the browser gets a random nonce in the cookie `athena_csrf`
   (HttpOnly, SameSite=Lax); every form carries `HMAC-SHA256(secret, nonce)`. The secret
   is random per web process and never leaves it. Other apps on the same host (cookies
   don't separate ports) can set the cookie but can't sign it. After a restart of the web
   process an open form is refused once; reloading the page fixes it.

Responses carry a strict Content-Security-Policy (scripts and styles only from
`/static`, `form-action 'self'`, `frame-ancestors 'self'`), `X-Content-Type-Options:
nosniff`, `Referrer-Policy: same-origin` and `Cache-Control: no-store`. Values are escaped
by the templates (autoescape). Messages after a redirect are fixed texts chosen by a code
in the URL, so a link can't put words on the page.

`/files/<id>` serves only files inside `ATHENA_DATA_DIR` that are in the file index. PDFs
open inline; other files are downloads, so nothing downloaded from ILIAS runs on the page.

## Tests

- Unit tests (`tests/unit/test_athena_webapp.py`, `test_athena_webapp_parts.py`) with
  Starlette's TestClient: every page and form, CSRF rejections, validation errors, the
  delete confirmation, settings fixed in Compose, no secret on any page.
- E2E (`tests/e2e/test_e2e_stack.py`, `test_e2e_webapp.py`): the dashboard renders the
  fixture data and serves a PDF and the stylesheet from the image; "Jetzt crawlen"
  through the form creates a job the worker runs; `/mcp` needs the token while `/` and
  `/health` don't; `docker-compose.yml` publishes the port on localhost only.
