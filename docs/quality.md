# Quality checks

How changes are verified in this repo, where each check lives and when it runs. These checks
apply to every change, whether written by hand, in an interactive Claude session or later by
[hephaistos](../hephaistos/README.md), which relies on them as its independent referee.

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
  (ILIAS, Telegram, Claude); they use fakes and recorded fixtures. Only ③ live checks do,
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
| models ↔ migrations in sync | ✅ | missing migrations | `athena/tests/test_athena_migrations.py` | `ci.yml` / `lint-test` |
| image builds | ✅ | broken Dockerfiles | `<app>/Dockerfile` | `<app>-image.yml` |
| end-to-end with the real images | ✅ | integration bugs: `docker compose up` of postgres, worker, connector, bot and a fake Telegram API; worker and bot health checks healthy; worker indexes and extracts fixture PDFs; connector auth, search, read, open assignments; bot `/start`, `/offen`, `/abgabe`, `/semester`, foreign chats ignored; bot changes visible to the connector; env file with empty values; bot token never in container logs; sheet deadline read from the sheet text; a fresh database backup restores into an empty database with the same data; status page renders fixture data and links search hits to the PDF, is not served by the connector and is published on localhost only | `tests/e2e/` (+ `tests/e2e/fakes/`, `tests/e2e/docker-compose.e2e.yml`) | `e2e.yml` |
| type checking (pyright: standard mode plus missing parameter types, missing type arguments, private usage, unneeded ignores) | ✅ | wrong types, unhandled `None`, wrong arguments | `pyproject.toml` (`[tool.pyright]`) | `ci.yml` / `lint-test` |
| diff coverage ≥ 90 % of changed lines (diff-cover; unit and DB tests only, E2E does not count) | ✅ | new code without tests | `pyproject.toml` (`[tool.coverage]`) | `ci.yml` / `lint-test` |
| property-based tests (Hypothesis) | 🔜 | edge cases in parsers and time logic (sheet names, `/abgabe`, schedules, DST) | `<app>/tests/test_<app>_*_properties.py` | `ci.yml` / `lint-test` |
| golden / contract tests | 🔜 | unnoticed interface changes: recorded anonymised ILIAS pages, MCP tool schemas, bot texts | `<app>/tests/fixtures/`, `<app>/tests/golden/` | `ci.yml` / `lint-test` |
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
| live smoke tests (read-only): one ILIAS course, Telegram `getMe`, connector `/health` + one search | 🔜 | changes on the outside (KIT, PFERD, Telegram) | `tests/live/` (marker `live`, excluded by default) | `nightly.yml` |
| full security scan of `main` and published images | 🔜 | newly disclosed vulnerabilities | – | `nightly.yml` |

Failures create a GitHub issue and a Telegram message.

### ④ After deployment

| Check | Status | Lives in |
|---|---|---|
| container health checks (`/health`; heartbeats of worker and bot via `athena health`) | ✅ | `docker-compose.yml`, `athena/src/athena/health.py` |
| alerts when the worker hangs or crawls stop finishing; optional outside ping (`ATHENA_HEALTHCHECK_URL`) | ✅ | `athena/src/athena/health.py`, `telegram_bot.py` |
| deploy script: backup before the update, release tag, pinned image version, rollback by deploying the previous version | ✅ | `scripts/deploy-athena.sh`, `tests/scripts/test_scripts_deploy.py` |
| server configuration: release images only, localhost ports, restart policies, health checks, backups | ✅ | `docker-compose.prod.yml`, `tests/scripts/test_scripts_compose.py` |
| post-deploy smoke tests, automatic rollback on failure | 🔜 | `scripts/deploy-athena.sh` |
| crawl failure alerts | ✅ | `athena/src/athena/notify.py` |
| daily database backups with rotation; alert when a backup fails or is overdue | ✅ | `athena/backup/backup.sh`, `athena/src/athena/health.py`, `tests/scripts/test_scripts_backup.py` |

## Maintenance

| Job | Status | What | Where |
|---|---|---|---|
| image cleanup | ✅ | weekly: deletes container image versions that only have `sha-*` tags, keeping the newest 10, anything younger than 7 days, releases, `main`, `latest` and untagged versions | `scripts/cleanup_images.py`, `cleanup-images.yml` |

## Where tests live

```
olymp/
├── <app>/tests/                 # tests of one app (unit, DB, property, golden)
│   ├── fixtures/                # recorded inputs (anonymised ILIAS pages, PDFs)
│   └── golden/                  # expected outputs (tool schemas, bot texts)
├── shared/tests/                # tests of the shared library
├── tests/                       # system-level tests across apps and images
│   ├── e2e/                     # docker compose up + real images + fakes
│   ├── scripts/                 # tests of the CI/maintenance scripts
│   │   └── fakes/               # fake Telegram API, fake ILIAS where needed
│   ├── upgrade/                 # last release → current
│   └── live/                    # against real services, nightly only
└── scripts/                     # check scripts used by CI (docs, settings, links)
```

Rule of thumb: a test that needs only one app's code goes into `<app>/tests/`; a test that
needs running containers, several apps or a previous release goes into `tests/`.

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
uv run pytest -m live tests/live         # 🔜 live smoke tests (needs real credentials)
```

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
