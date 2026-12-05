# Decisions

Short records of choices that shape the project. Newest first.

### Server-rendered web app for athena
athena's web app (#42, #88) is server-rendered HTML: Starlette routes and Jinja2
templates in the web process, plain CSS for light, dark and phones, and one small script
that refreshes a running crawl job; no build step, no Node, no CDN. The app is for
administration only (status, modules, sheet marks, settings, the ILIAS login): a few
lists and forms, which server-rendered pages handle well, while a single-page app would
add a second toolchain, a JSON API, generated types and an npm supply chain to keep up
to date. Writes are POST forms with CSRF protection (same-origin check plus an HMAC-signed
double-submit cookie), since the app has no login of its own and relies on the Umbrel
login. It is tested at three levels: Starlette's TestClient for every page and form,
HTTP E2E tests against the compose stack, and Playwright (Python, in `tests/e2e`, marker
`browser`) clicking through the real pages in Chromium, which also catches what only a
browser sees (the polling script, the Content-Security-Policy, a phone-sized screen;
#90). Supersedes "TypeScript frontends on a Python JSON API" for athena; apollo, which
needs charts and live views, can keep that choice.

### Modules only, managed in the database
athena knows modules, not semesters (#72). A module is a key (`os`), a name and one or
more ILIAS course refs, stored in the database and managed with `athena modules
list|add|remove` or in the web app (#88). At the start of a semester the owner
removes the old modules (with their files and downloads; events stay) and adds the new
ones. The hand-written semester YAML went away with everything that only it fed: lecture
and tutorial schedules, exam dates, admission rules, ECTS, `track_sheets`, and personal
state other than `submitted` (attended, presented, points, grade, notes). Claude is the
interface, and it only needs the material, the sheets and their ILIAS deadlines; a
semester file to keep in sync was the one manual step left, and a file mounted into the
container doesn't fit an Umbrel app. Downloads live in `<data_dir>/<module>/…`.

### Public images, private repository
The GHCR package `athena` is public; the repository stays private. umbrelOS pulls an app's
images through the Docker Engine API without registry credentials, even when the device
is logged in to GHCR (reproduced with Docker 29.9.3 and umbrelOS' daemon settings, #70).
A private image would need a manual `docker pull` over SSH before every install and
update, or a pull-through registry as an extra app on the device. A public image keeps
installs and updates in the umbrelOS UI and puts no GitHub token on the device. The price
is readable Python code for anyone who pulls the image; it contains no secrets, which
live only in the environment on the device. Nothing secret may ever be baked into the
image (`.dockerignore`, review of the `Dockerfile`).

### One private repository per app, no monorepo
athena, apollo and hephaistos each get their own private repository; "olymp" is the
name for the whole (GitHub topic) and for the one public repository, `rayzerlukas/olymp`:
the Umbrel community app store, holding only app manifests and compose files that point
at the released images, never code or secrets. The apps share almost nothing (the former
`olymp_shared` is ~100 lines and now part of athena), and a central tooling repository
would have to be public to be convenient. Repositories may diverge in details; each must
meet the minimum bar: tests, lint and types in CI and required on `main`, secret scan,
backups for state that can't be recreated, money integrations read-only. A new app
starts as a copy of athena's scaffolding. Supersedes "Monorepo with a uv workspace".

### TypeScript frontends on a Python JSON API (superseded for athena)
The web apps (athena's web app, later apollo's dashboards with charts and live data) are
TypeScript single-page apps; the backends stay Python. Server-rendered HTML (the first
status page) is enough for lists and forms but not for the interactive views apollo needs,
and one frontend stack for both apps beats two. Choices:

- **React + Vite + TypeScript (strict)**: the largest ecosystem (charts, tables, PDF
  viewer), and the stack Claude and hephaistos build most reliably. TanStack Query for
  server state, no global state library.
- **API**: the Python process serves a JSON API (FastAPI: OpenAPI from the pydantic
  models) and the built frontend as static files. No Node at runtime: the Dockerfile builds
  the frontend in a Node stage and copies `dist/` into the Python image.
- **Types from the backend**: `openapi-typescript` generates the API types; CI fails when
  the generated file is out of date (like `uv lock`), so frontend and backend can't drift.
- **Tooling**: npm (ships with Node; `package-lock.json` committed), Node version pinned in
  `.nvmrc`, Biome for lint + format (one fast tool, like ruff), `tsc --noEmit`, Vitest +
  Testing Library for components, Playwright (Python, in `tests/e2e`) for the browser E2E
  tests. All of them run in CI and pre-commit; Dependabot also updates npm.
- **Layout**: `web/` at the root of each app's repository; no shared UI package
  across repositories.
- **Access**: the web apps stay in the tailnet (`tailscale serve`), never behind Funnel.

Planned for the first web app (athena, #42); athena went with server-rendered pages
instead (see "Server-rendered web app for athena"). Still the plan for apollo.

### No notifications; Claude is the interface
athena has no Telegram bot and sends no messages (#64). The owner asks Claude what is
open and about the material, through the connector; a web app on the Umbrel handles
administration (#42). A bot was a second interface, a process and a secret for little
gain. A failing crawl shows at the top of the web app's dashboard, and the connector
tells Claude about it (#76). Supersedes "Telegram bot with polling and change-only alerts".

### Telegram bot with polling and change-only alerts (superseded)
Long polling needs no public endpoint. The worker alerts only when the crawl status
changes (failing / working again), so a persisting problem causes one message instead of
one every cycle. The daily `/offen` message is sent even when nothing is open, as a
reliable morning routine and implicit sign of life.

### Bearer token for the connector
Claude connects to custom connectors from Anthropic's cloud, so the connector must be
reachable from the internet. Custom connectors can send fixed request headers, so a long
random bearer token over HTTPS is the simplest adequate protection for a single user.
OAuth would add a lot of moving parts for no gain here.

### Postgres full-text search instead of embeddings
Lecture material is searched by precise terms; Postgres FTS with German + English
stemming is fast, needs no model, no extra service and no API costs, and Claude can
refine queries itself. Embeddings (pgvector) can be added later if recall is not good
enough.

### pypdf for text extraction
BSD-licensed, pure Python, good enough for slides exported from PowerPoint/LaTeX.
PyMuPDF extracts better but is AGPL. Scanned PDFs need OCR, which is not implemented.

### PFERD for ILIAS
PFERD (MIT) is built for KIT ILIAS, maintained, and handles the Shibboleth login,
course structure and downloads. athena pins an exact version, uses it as a library and
only adds non-interactive authenticators (incl. TOTP). All PFERD-specific code lives in
`src/athena/ilias/` so it can be replaced if needed.

### Versions in git tags only
No version strings to bump by hand; the Release workflow computes the next SemVer from
the app's last tag and injects it into the image.

### Umbrel as the home server
Easy to run at home with an app store for standard apps. athena and apollo are deployed
as images from GHCR; a public app-store repo will only hold app definitions, no code.
Deployment details follow when the device is set up.
