# Web app

athena's admin web app in the browser: is athena working, what is due, and the few
things to change by hand (modules, sheet marks, ILIAS login, connector token, settings).
It is the page the Umbrel app
opens to. There is no reading or learning UI here (no PDF viewer, no search): the
material is used through Claude and the [connector](connector.md) (#42).

The texts are German. Pages are server-rendered (Starlette + Jinja2 templates in
`src/athena/webapp/templates/`), styled with plain CSS in light and dark
(`prefers-color-scheme`) and work on a phone. There is no build step and no CDN; the one
small script (`static/app.js`) only refreshes a running job (crawl, login test), and the
page works without it.

## Pages

| Page | Path | Content |
|---|---|---|
| Übersicht | `/` | setup checklist, problems, last crawl and "Jetzt crawlen", open sheets, processes, documents ([dashboard](#dashboard)) |
| Module | `/modules` | the modules with their ILIAS refs, files and sheets; add a module; delete one ([modules](#modules)) |
| Modul löschen | `/modules/<key>/delete` | confirmation: what goes with the module ([modules](#modules)) |
| Blätter | `/sheets` | every exercise sheet by module with deadline and state; mark as submitted or not ([sheets](#sheets)) |
| ILIAS-Login | `/ilias` | KIT username, password and TOTP secret; "Login testen" ([ILIAS login](#ilias-login)) |
| Connector | `/connector` | generate or rotate the connector token; URL and how to add it in Claude ([connector](#connector)) |
| Token erneuern | `/connector/rotate` | confirmation before a new token replaces the old one ([connector](#connector)) |
| Einstellungen | `/settings` | crawl interval, videos on/off ([settings](#settings)) |

The navigation at the top links the six main pages (Übersicht, Module, Blätter,
ILIAS-Login, Connector, Einstellungen); the two confirmation pages are reached from their
page's button. After a form, the page shows a short message at the top (e.g. `Modul os
angelegt.`); invalid input is shown next to its field.

A first start needs no SSH: install, open the app, and the dashboard's checklist leads
through ILIAS login, modules and connector ([first start](#first-start)).

### Dashboard

From top to bottom:

- **Einrichtung** (setup checklist), only while something is missing: 1. ILIAS-Login
  (username and password set), 2. Module (at least one), 3. Connector (token set), each
  linking to its page and marked `erledigt` or `offen` ([first start](#first-start)).
  While it shows, the page doesn't say `Alles in Ordnung`.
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
  the job can't be queued (database busy), the page says so (503). Without modules the
  button is disabled with a link to the modules page, and a crawl request is refused
  (400): there is nothing to crawl. Without an ILIAS login a crawl is still possible (it
  indexes the files already there, as the E2E tests do); a hint links to the login page.
- **Offene Blätter**: all [open sheets](connector.md#open-sheets) (without an ILIAS
  deadline as "Abgabe unbekannt"; due within a day in red), with a link to the sheets page.
  On a phone, module and deadline always take a line each. With none open, the page says
  so in green only once there are modules and a crawl; before, in grey, what is missing.
- **Prozesse**: worker (running with heartbeat age, crawling now or the next planned
  crawl, or "automatisches Crawlen ist aus"; or not responding) and the last database
  backup (ok, failed, overdue, not set up). Dates, times and the backup file name never
  break inside; on a phone a line breaks between them.
- **Dokumente**: number of documents; documents without text (extracted, but no page has
  text: usually scans Claude can't read) and documents with an extraction error, as
  counts with up to 20 of each listed. Each links to the file. This is the current state
  of the `files` table, not only the last crawl. Without any documents it says so in
  grey (not "Alle Dokumente haben Text" in green).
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

Every exercise sheet, by module: deadline ("Abgabe unbekannt" without one, as on the
dashboard) and state (`offen`, `nicht abgegeben, Frist vorbei`, `abgegeben (manuell)`,
`in ILIAS abgegeben`), with an outlined button `Als abgegeben markieren` or `Als nicht
abgegeben markieren` (event `sheet_marked`, source `web`).

Who decides whether a sheet is submitted (`src/athena/submissions.py`):

1. **An ILIAS submission wins.** Every crawl marks each sheet with an own submission file
   (from the exercise's submission folder) as submitted, whatever was marked before.
   Such a sheet shows `in ILIAS abgegeben` and has no button; marking it as not submitted
   is refused (400), since the next crawl would undo it.
2. **A manual mark holds until then.** A sheet marked as submitted by hand stays so;
   crawls never reset it. A sheet marked as not submitted stays so until a crawl finds
   an ILIAS submission for it.

### ILIAS login

- **Benutzername**, **Passwort**, **TOTP-Secret**, written with `live_config.save` to the
  env file (`config_changed` event with the key names only); the worker uses them from its
  next crawl or job, without a restart.
- Secrets are never sent back: password and TOTP secret only show `gesetzt` or `nicht
  gesetzt`, also after an invalid submission. An **empty field keeps** the current value
  (a password of spaces only counts as empty). Values with a line break or `${` can't be
  stored in the env file and are refused next to the field, also for the username.
  The TOTP secret is removed with its own checkbox (`TOTP-Secret entfernen`); the password
  can only be replaced. The username is not a secret and is shown.
- The **TOTP secret** is checked before it is saved: spaces, dashes and lower case are
  accepted and normalised (upper case, no separators, no `=` padding); only base32
  (`A`–`Z`, `2`–`7`), at least 23 characters (112 bits, what pyotp needs; KIT's have 32),
  and a length that is valid base32. A 6-digit code is refused with a hint that the
  secret is meant. Invalid input is answered with 400 and the reason next to the field.
- A short guide to creating a **separate KIT TOTP token for athena**: in the KIT account
  self-service, add a new TOTP token, copy its secret (the text below the QR code), save
  it here. It is independent of the phone's token and can be revoked on its own
  ([ilias-crawler.md](ilias-crawler.md#kit-2fa-totp)).
- **Verbindung prüfen**: its button **Login testen** (only with username and password)
  queues a `test_login` job ([operations.md](operations.md#jobs)): the worker logs in to ILIAS once without
  downloading anything. The box shows its state like the crawl job on the dashboard
  (waiting, `Anmeldung bei ILIAS …`, `Login erfolgreich` or `Login fehlgeschlagen` with
  the reason in plain words), polled the same way, for an hour after it finished.
- Keys set in the Compose environment are shown read-only (`gesetzt`) and their fields
  are disabled, as on the [settings](#settings) page.

### Connector

- **Token:** without one, `Token erzeugen` generates `secrets.token_urlsafe(32)` (43
  characters) and saves it with `live_config.save`. It is shown **once**: in the answer to
  that POST itself (200, `Cache-Control: no-store`), not after a redirect, so it is never
  in a URL and never stored anywhere but the env file. Every other page shows only
  `gesetzt` and the last four characters (the token card of that answer says the same).
- **Rotating** an existing token needs the confirmation page `/connector/rotate` (the old
  token stops working at once, Claude is locked out until the new one is entered there).
  Its `confirm` field is bound to the token it replaces (an HMAC with the web process's
  secret): a POST without it, or with the confirmation of an earlier token, is refused
  (400). So reloading the page that shows the new token (the browser re-sends the form)
  doesn't rotate again; the token shown stays valid.
- A token **shorter than 32 characters** or blank (set by hand) counts as none: `/mcp`
  refuses it, the page says "Token zu kurz, bitte neu erzeugen" and offers `Token
  erzeugen` without a confirmation; the checklist shows the step as open.
- The web process reads the token live (`live_config.current_token`): the new one applies
  to the next `/mcp` request, without a restart.
- **URL:** if the page was opened through a Tailscale name (`<machine>.<tailnet>.ts.net`,
  from `Host` or `X-Forwarded-Host`, any port), the connector URL is
  `https://<that name>/mcp` (Funnel serves `/mcp` on 443); otherwise the page shows
  `https://<dein-gerät>.<tailnet>.ts.net/mcp` and explains what to put in.
- **In Claude:** Settings → Connectors → Add custom connector, name, URL and the request
  header `Authorization: Bearer <Token>` ([connector.md](connector.md#adding-it-to-claude)).
- A token set in the Compose environment can't be changed here; the page says so.

### First start

With the store's Compose file (`ATHENA_ENV_FILE` in a directory the containers can write)
nothing has to be entered over SSH. `athena web` starts **without a connector token** and
logs a warning; `/mcp*` refuses every request (401) until a token is set, whatever header
is sent ([connector.md](connector.md#security)). The worker starts too and crawls nothing
until there are credentials and modules.

1. **Open the app** (on the Umbrel: its icon, behind the Umbrel login). The dashboard
   shows the checklist **Einrichtung** with three steps, each `offen` or `erledigt` and
   linking to its page: ILIAS-Login, Module, Connector.
2. **ILIAS-Login:** Benutzername, Passwort and TOTP-Secret (best a token created only for
   athena, the page explains how), `Speichern`, then `Login testen`. The box below the
   button shows `Anmeldung bei ILIAS …` and then `Login erfolgreich` (or why the login
   failed) without reloading by hand.
3. **Module:** for each course `Schlüssel` (e.g. `os`), `Name` and `ILIAS-Refs` (the
   number after `ref_id=` in the course URL, or the whole URL), `Hinzufügen`. Then
   `Jetzt crawlen` on the dashboard downloads them right away (the first crawl takes a
   while); otherwise the next scheduled crawl does.
4. **Connector:** `Token erzeugen`, copy the token shown (once) into a password
   manager. The page shows the connector URL and the steps for Claude.
5. **Funnel** (outside athena): make only `/mcp` public with Tailscale Funnel
   ([deployment.md](deployment.md#tailscale)); this is the one step that needs the
   Tailscale app or a shell on the server.
6. **In Claude:** Settings → Connectors → Add custom connector with the URL and the header
   `Authorization: Bearer <Token>` ([connector.md](connector.md#adding-it-to-claude)).

Once all three steps of the checklist are done, it disappears and the dashboard says
`Alles in Ordnung` (or shows what needs attention). The same flow is clicked through in
Chromium by the browser tests ([tests](#tests)).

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
| `/ilias` | GET, POST | show, save the ILIAS login |
| `/ilias/test` | POST | queue a `test_login` job |
| `/connector` | GET | token state, URL, steps for Claude |
| `/connector/rotate` | GET | confirmation before a new token replaces the old one |
| `/connector/token` | POST | generate a token (`confirm=rotate` to replace one); shown once in the answer |
| `/settings` | GET, POST | show, save |
| `/files/<id>` | GET | a file from the index |
| `/static/…` | GET | `app.css`, `app.js`, `favicon.svg` |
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
`job_requested`; never a secret value). A logged-in browser could still be made to send a form by another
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

- Unit tests (`tests/unit/test_athena_webapp.py`, `test_athena_webapp_parts.py`,
  `test_athena_webapp_login.py`) with Starlette's TestClient: every page and form, CSRF
  rejections, validation errors (TOTP secret), the delete confirmation, settings fixed in
  Compose, no secret on any page (password, TOTP secret, old and new token), the token
  shown once, the rotation confirmation, the setup checklist, `/mcp` closed without a
  token until the web app generates one.
- E2E (`tests/e2e/test_e2e_stack.py`, `test_e2e_webapp.py`): the dashboard renders the
  fixture data and serves a PDF and the stylesheet from the image; "Jetzt crawlen"
  through the form creates a job the worker runs; `/mcp` needs the token while `/` and
  `/health` don't; `docker-compose.yml` publishes the port on localhost only.
  `test_e2e_first_start.py`: the stack starts without a token and `/mcp` answers 401
  (no header, empty, `Bearer`, `Bearer `); a token generated through the web app's form
  opens it, rotating needs the confirmation; the ILIAS login saved through the form
  (crawling switched off first) and "Login testen" against the fake ILIAS succeed.
- Browser (`tests/e2e/test_e2e_webapp_browser.py`, marker `browser`, Playwright with
  Chromium against the same compose stack): the checklist on a first start; generating
  the token in the page opens `/mcp`, rotating it on the confirmation page locks the old
  one out (401) and lets the new one in (200); a module added in the form, "Jetzt
  crawlen" until the job box says `Crawl abgeschlossen` (polled by `app.js`), its sheet
  under "Offene Blätter", marked as submitted on the sheets page, then the module deleted
  through its confirmation page (folder gone); crawling switched off in the settings,
  the ILIAS login saved and "Login testen" until `Login erfolgreich` shows; every page
  on a phone-sized screen (no horizontal overflow). Each page fails the test on a console
  error or uncaught exception, so a script, style or icon blocked by the CSP or missing
  is caught. How to run them: [quality.md](../quality.md#browser-tests).
