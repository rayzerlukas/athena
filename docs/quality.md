# Quality checks

How changes are verified in this repo, where each check lives and when it runs. These checks
apply to every change, whether written by hand, in an interactive Claude session or later by
[hephaistos](../_migrate/hephaistos/README.md), which relies on them as its independent referee.

Status: ✅ in place · 🔜 planned

## Layers

```
 ① local (pre-commit, seconds)          ruff, format, lockfile, secrets, file size
        │ commit
        ▼
 ② pull request (GitHub Actions,        lint, types, unit/DB/property/golden tests,
    required checks, minutes)           diff coverage, migrations, docs, E2E, security
        │ merge (only if all green)
        ▼
 ③ nightly (GitHub Actions)             mutation tests, live smoke tests, full security scan
        │
        ▼
 ④ after deployment (server)            health checks, smoke tests, rollback on failure
```

Principles:

- **Fast feedback first:** cheap checks run earlier (locally, then in CI); slow or
  external ones run nightly.
- **Deterministic:** checks in ① and ② never touch the internet services athena talks to
  (ILIAS, Claude); they use fakes and recorded fixtures. Only ③ live checks do,
  read-only and with their own secrets.
- **Required means required:** every check in ② is a required status check on `main`;
  nothing merges red, including automated changes.
- **Every bug gets a check:** a bug found in real use gets a regression test in the layer
  that would have caught it earliest.

## Checks

### ① Local (pre-commit)

| Check | Status | Config |
|---|---|---|
| ruff lint + format | ✅ | `pyproject.toml` (`[tool.ruff]`), `.pre-commit-config.yaml` |
| pyright | ✅ | `pyproject.toml` (`[tool.pyright]`), `.pre-commit-config.yaml` |
| `uv lock` up to date | ✅ | `.pre-commit-config.yaml` |
| no commits on `main`, files ≤ 1 MB, no private keys | ✅ | `.pre-commit-config.yaml` |
| secret scan (gitleaks) | ✅ | `.pre-commit-config.yaml` |
| settings documented, docs links valid (when `.md`, `.env.example` or settings change) | ✅ | `.pre-commit-config.yaml` (local hooks) |

### ② Pull request (required)

| Check | Status | Catches | Lives in | Workflow / job |
|---|---|---|---|---|
| ruff lint + format | ✅ | style, obvious errors | `pyproject.toml` | `ci.yml` / `lint-test` |
| unit and database tests | ✅ | logic errors | `<app>/tests/` | `ci.yml` / `lint-test` |
| models ↔ migrations in sync | ✅ | missing migrations | `tests/unit/test_athena_migrations.py` | `ci.yml` / `lint-test` |
| image builds | ✅ | broken Dockerfiles | `<app>/Dockerfile` | `<app>-image.yml` |
| end-to-end with the real images | ✅ | integration bugs: `docker compose up` of postgres, worker, web (web app + connector) and backup; web health check (`/health`) healthy; worker health check healthy; modules added with `athena modules add` in a one-off container before the worker starts, `modules list/add/remove` in the running worker; worker indexes and extracts fixture PDFs; one web port: `/mcp` needs the token (also `/mcp/`, `/mcpx`), `/` and `/health` don't, `/mcp/` is answered without a redirect; connector search, read, open assignments with crawl health through `/mcp`; env file with empty values; sheet deadline read from the ILIAS exercise page (not from the sheet text), times in local time; a fresh database backup restores into an empty database with the same data; web app dashboard renders fixture data and serves a PDF and its stylesheet from the image; "Jetzt crawlen" through the web app's form (CSRF cookie, token, same origin) creates a `crawl` job the worker runs; the web port is published on localhost only; a `crawl` job inserted into the database is run by the worker and recorded as a crawl; credentials saved live reach the worker, whose `test_login` job logs in to a fake ILIAS (Shibboleth with TOTP) and reports a wrong password in plain words, without secrets in the event log; a rotated connector token applies without a restart; first start: the stack starts without a connector token and `/mcp` refuses every request (401, also `Bearer ` and no header) until a token generated through the web app's form opens it; rotating it there needs a confirmation; the ILIAS login saved through the web app's form and its "Login testen" against the fake ILIAS | `tests/e2e/` (+ `tests/e2e/docker-compose.e2e.yml`) | `e2e.yml` |
| browser end-to-end (Playwright, Chromium) on the same stack | ✅ | what only a browser shows: the polling script (`app.js`) finishing a job in the page, scripts, styles or icons blocked by the Content-Security-Policy or missing (any console error or uncaught exception fails), forms and links as a person clicks them, a phone-sized screen. Flow: first-start checklist; token generated in the page opens `/mcp`, rotated on the confirmation page (old 401, new 200); module added, "Jetzt crawlen" until done, its sheet open on the dashboard, marked as submitted, module deleted through the confirmation page; crawling off, ILIAS login, "Login testen" until `Login erfolgreich`; every page at 360 px without horizontal overflow ([browser tests](#browser-tests)) | `tests/e2e/test_e2e_webapp_browser.py` (marker `browser`) | `e2e.yml` (after the HTTP tests, same stack) |
| type checking (pyright: standard mode plus missing parameter types, missing type arguments, private usage, unneeded ignores) | ✅ | wrong types, unhandled `None`, wrong arguments | `pyproject.toml` (`[tool.pyright]`) | `ci.yml` / `lint-test` |
| diff coverage ≥ 90 % of changed lines (diff-cover; unit and DB tests only, E2E does not count) | ✅ | new code without tests | `pyproject.toml` (`[tool.coverage]`) | `ci.yml` / `lint-test` |
| property-based tests (Hypothesis) | 🔜 | edge cases in parsers and time logic (sheet names, schedules, DST) | `<app>/tests/test_<app>_*_properties.py` | `ci.yml` / `lint-test` |
| golden / contract tests | 🔜 | unnoticed interface changes: recorded anonymised ILIAS pages, MCP tool schemas | `<app>/tests/fixtures/`, `<app>/tests/golden/` | `ci.yml` / `lint-test` |
| upgrade test | 🔜 | broken upgrades: database of the last release → current migrations → checks | `tests/upgrade/` | `ci.yml` / `upgrade` |
| configuration check | ✅ | `.env.example` must load; every setting documented in `docs/<app>/configuration.md` and present in `.env.example` (commented lines count); no stale variables in either | `scripts/check_settings_docs.py`, `tests/scripts/` | `ci.yml` / `lint-test` |
| docs links | ✅ | broken relative links and anchors (GitHub heading slugs) in all Markdown files | `scripts/check_links.py`, `tests/scripts/` | `ci.yml` / `lint-test` |
| dependency audit (pip-audit / OSV) | 🔜 | vulnerable dependencies | `uv.lock` | `security.yml` |
| static security analysis (Semgrep / Bandit) | 🔜 | risky code patterns | `.semgrep.yml` | `security.yml` |
| image scan (Trivy) | 🔜 | vulnerable OS packages in images | – | `security.yml` |

### ③ Nightly

| Check | Status | Catches | Lives in | Workflow |
|---|---|---|---|---|
| mutation testing (mutmut) on core modules | 🔜 | tests that don't actually detect bugs | `pyproject.toml` (`[tool.mutmut]`) | `nightly.yml` |
| live smoke tests (read-only): one ILIAS course, connector `/health` + one search | 🔜 | changes on the outside (KIT, PFERD) | `tests/live/` (marker `live`, excluded by default) | `nightly.yml` |
| full security scan of `main` and published images | 🔜 | newly disclosed vulnerabilities | – | `nightly.yml` |

Failures create a GitHub issue.

### ④ After deployment

| Check | Status | Lives in |
|---|---|---|
| container health checks (`/health`; worker heartbeat via `athena health`) | ✅ | `docker-compose.yml`, `src/athena/health.py` |
| web app dashboard shows a hanging worker, failed or stale crawls and failing backups in a banner; optional outside ping (`ATHENA_HEALTHCHECK_URL`) | ✅ | `src/athena/health.py`, `src/athena/webapp/dashboard.py` |
| deploy script: backup before the update, release tag, pinned image version, rollback by deploying the previous version | ✅ | `scripts/deploy.sh`, `tests/scripts/test_scripts_deploy.py` |
| server configuration: release images only, localhost ports, restart policies, health checks, backups | ✅ | `docker-compose.prod.yml`, `tests/scripts/test_scripts_compose.py` |
| post-deploy smoke tests, automatic rollback on failure | 🔜 | `scripts/deploy.sh` |
| daily database backups with rotation; web app warns when a backup fails or is overdue | ✅ | `backup/backup.sh`, `src/athena/health.py`, `tests/scripts/test_scripts_backup.py` |

## Maintenance

| Job | Status | What | Where |
|---|---|---|---|
| image cleanup | ✅ | weekly: deletes container image versions that only have `sha-*` tags, keeping the newest 10, anything younger than 7 days, releases, `main`, `latest` and untagged versions | `scripts/cleanup_images.py`, `cleanup-images.yml` |

## Where tests live

```
athena/  (repository)
├── src/athena/                  # the code
├── tests/
│   ├── unit/                    # unit, DB, property and golden tests
│   │   ├── fixtures/            # recorded inputs (anonymised ILIAS pages, PDFs)
│   │   └── golden/              # expected outputs (tool schemas)
│   ├── e2e/                     # system level: docker compose up + real images + fakes
│   ├── scripts/                 # tests of the CI/maintenance scripts
│   │   └── fakes/               # fake ILIAS where needed
│   ├── upgrade/                 # last release → current
│   └── live/                    # against real services, nightly only
└── scripts/                     # check scripts used by CI (docs, settings, links)
```

Rule of thumb: a test that needs only athena's code goes into `tests/unit/`; a test that
needs running containers, the scripts or a previous release goes into another folder
under `tests/`.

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
uv run pytest -m live tests/live         # 🔜 live smoke tests (needs real credentials)
```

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

## Roadmap

Ordered by value; each item is independent.

1. ✅ End-to-end tests with docker compose. On its first run it found a real bug: `/semester`
   showed database decimals as `18.00/20.00` and `6.0 ECTS`.
2. ✅ Configuration and docs checks. On their first run they found two settings missing
   in `.env.example` (`ATHENA_MCP_MAX_PAGES`, `ATHENA_TELEGRAM_API_URL`).
3. ✅ Type checking and diff coverage. pyright found no runtime bugs, but `Weekday.index`
   shadowed `str.index`; setting up coverage showed that SQLAlchemy's greenlets hid covered
   lines (fixed with `concurrency = greenlet`). Full strict mode is left out: it mostly
   reports untyped third-party libraries (PFERD, PyYAML, python-telegram-bot).
4. Property-based tests for parsers and time logic
5. Security workflow (dependency audit, Semgrep, Trivy)
6. Upgrade test (once the first release exists)
7. Golden/contract tests with anonymised ILIAS fixtures
8. Nightly: live smoke tests, mutation testing
