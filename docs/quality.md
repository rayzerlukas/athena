# Quality checks

How changes are verified, where each check lives and when it runs. The checks apply to
every change, whether written by hand or by an agent.

## Layers

```
 ① local (pre-commit, seconds)          ruff, format, types, lockfile, secrets, docs
        │ commit
        ▼
 ② pull request (GitHub Actions,        lint, types, unit/DB tests, diff coverage,
    required checks, minutes)           migrations, docs, image build, E2E
        │ merge (only if all green)
        ▼
 ③ after deployment (server)            health checks, backups, dashboard warnings
```

Principles:

- **Fast feedback first:** cheap checks run earlier (locally, then in CI).
- **Deterministic:** checks never touch the internet services athena talks to (ILIAS,
  Claude); they use a fake ILIAS (`tests/unit/fake_ilias.py`) and fixtures.
- **Required means required:** the CI checks are required status checks on `main`;
  nothing merges red, including automated changes.
- **Every bug gets a check:** a bug found in real use gets a regression test in the layer
  that would have caught it earliest.

## Checks

### ① Local (pre-commit)

| Check | Config |
|---|---|
| ruff lint + format | `pyproject.toml` (`[tool.ruff]`), `.pre-commit-config.yaml` |
| pyright | `pyproject.toml` (`[tool.pyright]`), `.pre-commit-config.yaml` |
| `uv lock` up to date | `.pre-commit-config.yaml` |
| no commits on `main`, files ≤ 1 MB, no private keys | `.pre-commit-config.yaml` |
| secret scan (gitleaks) | `.pre-commit-config.yaml` |
| settings documented, docs links valid (when `.md`, `.env.example` or settings change) | `.pre-commit-config.yaml` (local hooks) |

### ② Pull request (required)

| Check | Catches | Lives in | Workflow / job |
|---|---|---|---|
| ruff lint + format | style, obvious errors | `pyproject.toml` | `ci.yml` / `lint-test` |
| unit and database tests | logic errors | `tests/unit/`, `tests/scripts/` | `ci.yml` / `lint-test` |
| models ↔ migrations in sync | missing migrations | `tests/unit/test_athena_migrations.py` | `ci.yml` / `lint-test` |
| image builds | broken Dockerfile | `Dockerfile` | `athena-image.yml` |
| end-to-end with the real images | integration bugs: `docker compose up` of postgres, worker, web and backup with health checks; modules via the CLI; indexing and extraction of fixture PDFs; `/mcp` token handling on the shared port and connector tools over HTTP; sheet deadlines from a fake ILIAS exercise page; backup and restore; the web app's forms (CSRF) queueing jobs the worker runs; live settings (credentials, token rotation) without a restart; first start without a token; "Login testen" against a fake ILIAS ([E2E tests](#e2e-tests)) | `tests/e2e/` (+ `tests/e2e/docker-compose.e2e.yml`) | `e2e.yml` |
| browser end-to-end (Playwright, Chromium) on the same stack | what only a browser shows: the polling script, resources blocked by the Content-Security-Policy or missing (any console error fails), forms and links as a person clicks them, a phone-sized screen ([browser tests](#browser-tests)) | `tests/e2e/test_e2e_webapp_browser.py` (marker `browser`) | `e2e.yml` (after the HTTP tests, same stack) |
| type checking (pyright: standard mode plus missing parameter types, missing type arguments, private usage, unneeded ignores) | wrong types, unhandled `None`, wrong arguments | `pyproject.toml` (`[tool.pyright]`) | `ci.yml` / `lint-test` |
| diff coverage ≥ 90 % of changed lines (diff-cover; unit and DB tests only, E2E does not count) | new code without tests | `pyproject.toml` (`[tool.coverage]`) | `ci.yml` / `lint-test` |
| configuration check | `.env.example` must load; every setting documented in `docs/athena/configuration.md` and present in `.env.example` (commented lines count); no stale variables in either | `scripts/check_settings_docs.py`, `tests/scripts/` | `ci.yml` / `lint-test` |
| docs links | broken relative links and anchors (GitHub heading slugs) in all Markdown files | `scripts/check_links.py`, `tests/scripts/` | `ci.yml` / `lint-test` |

### ③ After deployment

| Check | Lives in |
|---|---|
| container health checks (`/health`; worker heartbeat via `athena health`) | `docker-compose.yml`, `src/athena/health.py` |
| web app dashboard shows a hanging worker, failed or stale crawls and failing backups in a banner; optional outside ping (`ATHENA_HEALTHCHECK_URL`) | `src/athena/health.py`, `src/athena/webapp/dashboard.py` |
| deploy script: backup before the update, release tag, pinned image version, rollback by deploying the previous version | `scripts/deploy.sh`, `tests/scripts/test_scripts_deploy.py` |
| server configuration: release images only, localhost ports, restart policies, health checks, backups | `docker-compose.prod.yml`, `tests/scripts/test_scripts_compose.py` |
| daily database backups with rotation; web app warns when a backup fails or is overdue | `backup/backup.sh`, `src/athena/health.py`, `tests/scripts/test_scripts_backup.py` |

## Maintenance

| Job | What | Where |
|---|---|---|
| image cleanup | weekly: deletes container image versions that only have `sha-*` tags, keeping the newest 10, anything younger than 7 days, releases, `main`, `latest` and untagged versions | `scripts/cleanup_images.py`, `cleanup-images.yml` |

## Where tests live

```
tests/
├── unit/        # unit and DB tests; fake_ilias.py (fake KIT ILIAS login, also used by E2E)
├── e2e/         # system level: docker compose up with the real images, browser tests
└── scripts/     # tests of the deploy, backup, check and maintenance scripts
```

Rule of thumb: a test that needs only athena's code goes into `tests/unit/`; a test that
needs running containers goes into `tests/e2e/`, one of a script into `tests/scripts/`.

## Running checks locally

```bash
uv run pre-commit run --all-files        # layer ①
uv run pyright                           # type check
uv run pytest                            # unit/DB tests (needs ATHENA_TEST_DATABASE_URL)
uv run pytest --cov --cov-report=xml && uv run diff-cover coverage.xml --compare-branch=origin/main --fail-under=90
uv run python scripts/check_settings_docs.py  # settings ↔ .env.example ↔ docs
uv run python scripts/check_links.py     # Markdown links and anchors
uv run pytest tests/e2e                  # end-to-end (needs Docker; builds the images)
E2E_NO_BUILD=1 uv run pytest tests/e2e   # reuse existing images (ATHENA_IMAGE)
E2E_KEEP=1 uv run pytest tests/e2e       # keep the stack for inspection afterwards
uv run pytest tests/e2e -m browser       # only the browser tests (still starts the stack)
uv run pytest tests/e2e -m "not browser" # only the HTTP E2E tests
```

## E2E tests

`tests/e2e/` builds the images and starts the stack with Docker Compose (project
`athena-e2e`, port 18080, a fake ILIAS as an extra service). Besides the web app tests
([web-app.md](athena/web-app.md#tests)) it covers:

- **Startup:** all services run and are healthy, started from an env file with empty
  values (`KEY=`); modules are added with `athena modules add` in a one-off container
  before the worker starts; `athena modules list|add|remove` in the running worker.
- **Crawl:** the worker indexes and extracts the fixture PDFs; a sheet's deadline comes
  from the fake ILIAS exercise page, not from the sheet text; the connector returns times
  in local time with their UTC offset.
- **Connector on the shared port:** `/health` and `/` need no token; `/mcp`, `/mcp/` and
  `/mcpx` do; `/mcp/` is answered without a redirect; percent-encoded paths (`/%6dcp`)
  can't bypass the token check; search and read through `/mcp`.
- **Jobs and live settings:** a `crawl` job inserted directly into the database is run by
  the worker and recorded as a crawl; credentials saved live reach the worker, whose
  `test_login` job logs in to the fake ILIAS (Shibboleth with TOTP) and reports a wrong
  password in plain words, with no secret in the event log; a rotated connector token
  applies without a restart.
- **Backups:** a fresh database backup restores into an empty database with the same
  data.
- **Compose:** `docker-compose.yml` publishes the web port on localhost only.

## Browser tests

`tests/e2e/test_e2e_webapp_browser.py` drives the web app with Playwright (Python, sync
API, no pytest plugin) in headless Chromium, against the stack the other E2E tests start
(one stack per run; the file sorts last, so in CI they run after the HTTP tests). They are
marked `browser` (`pyproject.toml`), so `-m browser` or `-m "not browser"` selects them.

- **Chromium:** `ATHENA_E2E_CHROMIUM=/path/to/chrome` if set; else
  `/opt/pw-browsers/chromium` if it exists (preinstalled in some dev containers); else
  Playwright's own full Chromium (`channel="chromium"`, new headless mode):
  `uv run playwright install chromium` once per Playwright version (CI:
  `uv run playwright install --with-deps chromium`). Not the headless shell: it skips
  things a real browser does, e.g. it never asks for a favicon, so a missing icon would
  go unnoticed.
- **No fixed sleeps:** every wait is Playwright's auto-waiting or `expect(...)`; jobs get
  up to 2 minutes (`JOB_TIMEOUT_MS`), since a job may queue behind a scheduled crawl.
- **Never the real ILIAS:** the crawl runs without credentials (it indexes the fixture
  files written into the new module's folder); the ILIAS login is saved only after the
  settings page switched crawling off and the worker took that up, and it is removed
  afterwards. The module test switches scheduled crawls off as well, so none runs while
  it opens the delete page. Every test that changes the stack (token, login, crawl
  interval, the added module) puts it back in `finally`.
- **Debugging:** `E2E_KEEP=1` keeps the stack; open <http://127.0.0.1:18080> in a browser.
  For a trace, wrap a test's context in `context.tracing.start(screenshots=True,
  snapshots=True)` / `context.tracing.stop(path="trace.zip")` and open it with
  `uv run playwright show-trace trace.zip`; no traces are recorded by default.
- The four browser tests take about 25 s on top of the stack (locally, plus starting
  Chromium).
