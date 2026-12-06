# Decisions

Short records of the choices that shape athena, and why they were made.

### Claude is the interface; no notifications
athena sends no messages. You ask Claude what is open and about the material, through
the [connector](athena/connector.md); the [web app](athena/web-app.md) handles
administration. A chat bot would be a second interface, a process and a secret for
little gain. A failing crawl shows at the top of the web app's dashboard, and the
connector tells Claude about it ([crawl health](athena/connector.md#crawl-health)).

### Server-rendered web app
The web app is server-rendered HTML: Starlette routes and Jinja2 templates in the web
process, plain CSS for light, dark and phones, and one small script that refreshes a
running job; no build step, no Node, no CDN. The app is for administration only (status,
modules, sheet marks, settings, the ILIAS login): a few lists and forms, which
server-rendered pages handle well. A TypeScript single-page app was considered instead
and not chosen, because it would add a second toolchain, a JSON API, generated types and
an npm supply chain to keep up to date. Writes are POST forms with CSRF protection
(same-origin check plus an HMAC-signed double-submit cookie), since the app has no login
of its own and relies on the Umbrel login. It is tested at three levels: Starlette's
TestClient for every page and form, HTTP E2E tests against the compose stack, and
Playwright in Chromium, which also catches what only a browser sees (the polling script,
the Content-Security-Policy, a phone-sized screen).

### Modules only, managed in the database
athena knows modules, not semesters. A module is a key (`os`), a name and one or more
ILIAS course refs, stored in the database and managed with `athena modules
list|add|remove` or in the web app. At the start of a semester you remove the old
modules (with their files and downloads; events stay) and add the new ones. athena
stores no lecture schedules, exam dates or personal state other than `submitted`:
Claude only needs the material, the sheets and their ILIAS deadlines. A hand-maintained
semester file was not chosen because it is a manual step to keep in sync and a file
mounted into the container doesn't fit an Umbrel app. Downloads live in
`<data_dir>/<module>/…`.

### Public images, private repository
The GHCR package `athena` is public; the repository stays private. umbrelOS pulls an
app's images through the Docker Engine API without registry credentials, even when the
device is logged in to GHCR (reproduced with Docker 29.9.3 and umbrelOS' daemon
settings). A private image would need a manual `docker pull` over SSH before every
install and update, or a pull-through registry as an extra app on the device. A public
image keeps installs and updates in the umbrelOS UI and puts no GitHub token on the
device. The price is readable Python code for anyone who pulls the image; it contains no
secrets, which live only in the environment on the device. Nothing secret may ever be
baked into the image (`.dockerignore`, review of the `Dockerfile`).

### One private repository per app
Each self-hosted app gets its own private repository; apollo and hephaistos material waits
in `_migrate/` until it has moved. "olymp" is the name for the whole (GitHub topic) and
for the one public repository, `rayzerlukas/olymp`: the Umbrel community app store,
holding only app manifests and compose files that point at the released images, never code
or secrets. A monorepo was not chosen because the apps share almost nothing (athena's
settings base class, logging and versioning live in `athena.common`), and a central
tooling repository would have to be public to be convenient. Repositories may diverge in
details; each must meet the minimum bar: tests, lint and types in CI and required on
`main`, secret scan, backups for state that can't be recreated, money integrations
read-only. A new app starts as a copy of athena's scaffolding.

### Bearer token for the connector
Claude connects to custom connectors from Anthropic's cloud, so the connector must be
reachable from the internet. Custom connectors can send fixed request headers, so a long
random bearer token over HTTPS is the simplest adequate protection for a single user.
OAuth would add a lot of moving parts for no gain here.

### Postgres full-text search instead of embeddings
Lecture material is searched by precise terms; Postgres FTS with German + English
stemming is fast, needs no model, no extra service and no API costs, and Claude can
refine queries itself.

### Postgres as the job queue
The web process asks the worker to crawl or test the ILIAS login by inserting a row into
`jobs`; the worker polls it (`SELECT … FOR UPDATE SKIP LOCKED`). Postgres is already
there, so no Redis or Celery is needed, and jobs and scheduled crawls run one at a time
in the same process.

### pypdf for text extraction
BSD-licensed, pure Python, good enough for slides exported from PowerPoint/LaTeX.
PyMuPDF extracts better but is AGPL. Scanned PDFs need OCR, which athena does not do.

### PFERD for ILIAS
PFERD (MIT) is built for KIT ILIAS, maintained, and handles the Shibboleth login,
course structure and downloads. athena pins an exact version, uses it as a library and
only adds non-interactive authenticators (incl. TOTP). All PFERD-specific code lives in
`src/athena/ilias/` so it can be replaced if needed.

### Versions in git tags only
No version strings to bump by hand; the Release workflow computes the next SemVer from
the last tag and injects it into the image.

### Umbrel as the home server
Easy to run at home, with an app store for standard apps. athena is deployed as images
from GHCR; the public app store `rayzerlukas/olymp` holds only the app definition, no
code.
