# Development

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync                                         # athena and dev tools into .venv
uv run pre-commit install                       # git hooks, once per clone
docker compose -f docker-compose.dev.yml up -d  # Postgres on 127.0.0.1:5432 (+ athena_test)
cp .env.example .env                            # local settings, never committed
```

## Running locally

With uv:

```bash
uv run athena modules add os 123456 --name Betriebssysteme
uv run athena run    # worker
uv run athena web    # second terminal: http://127.0.0.1:8080, connector at /mcp
```

As containers (`docker-compose.yml`: postgres, worker, web, backup; downloads in
`./data`, backups in `./backups`):

```bash
mkdir -p data
docker compose up -d --build
docker compose exec athena-worker athena modules add os 123456
```

Compose reads two extra variables from `.env`: `ATHENA_IMAGE` (image to run, default
`athena:local`) and `ATHENA_WEB_PUBLISH_PORT` (host port, default `8080`, always bound
to `127.0.0.1`).

The web app saves the ILIAS login, settings and the connector token only when
`ATHENA_ENV_FILE` names a writable file. It must be a real environment variable (`.env`
cannot set it), e.g. `export ATHENA_ENV_FILE=.env.local` before `uv run` (ignored by git).
Without it, set `ATHENA_MCP_TOKEN` (at least 32 characters) and the `ATHENA_ILIAS_*` login
in `.env`.

To try the connector with Claude Code, use the token from `.env` or the one the web app
showed:

```bash
export ATHENA_MCP_TOKEN=<token>
claude mcp add --transport http athena http://localhost:8080/mcp \
  --header "Authorization: Bearer $ATHENA_MCP_TOKEN"
```

## Tests

| Layer | Where | For |
|---|---|---|
| Unit and database | `tests/unit/` | Anything that needs only athena's code and Postgres |
| Scripts | `tests/scripts/` | `backup/backup.sh` and the scripts in `scripts/` |
| End-to-end | `tests/e2e/` | Startup, configuration, Compose, Dockerfile, worker and web process together |
| Browser | `tests/e2e/test_e2e_webapp_browser.py` (marker `browser`) | What only a browser shows: scripts, CSP, forms, phone layout |

Tests never contact the real ILIAS; they use a fake (`tests/unit/fake_ilias.py`). Every
bug found in real use gets a regression test in the earliest layer that would have
caught it. Test file names must be unique across the repository (`test_athena_*.py`,
`test_scripts_*.py`, `test_e2e_*.py`).

```bash
uv run pytest            # unit, database and script tests
```

Database tests use `ATHENA_TEST_DATABASE_URL` (from the environment or `.env`; the value
in `.env.example` matches `docker-compose.dev.yml`). That database is wiped on every run.
Without it, database tests are skipped and listed at the end of the run.

```bash
uv run pytest tests/e2e                    # builds the image, starts the stack
E2E_NO_BUILD=1 uv run pytest tests/e2e     # use an existing image (ATHENA_IMAGE)
E2E_KEEP=1 uv run pytest tests/e2e         # keep the stack (http://127.0.0.1:18080)
uv run pytest tests/e2e -m "not browser"   # skip the browser tests
```

The E2E stack is `docker-compose.yml` plus `tests/e2e/docker-compose.e2e.yml` (project
`athena-e2e`, port 18080, fake ILIAS service). Run it for changes to startup,
configuration, Compose, the Dockerfile or the interaction between worker and web process.
The browser tests need Chromium: `ATHENA_E2E_CHROMIUM=/path/to/chrome`, or
`uv run playwright install chromium` once.

### Database migrations

After changing `src/athena/db/models.py`:

```bash
ATHENA_DATABASE_URL=postgresql+asyncpg://athena:athena@localhost:5432/athena \
  uv run alembic revision --autogenerate -m "describe the change"
```

Review the generated file. `test_migrations_match_models` fails if models and migrations
disagree.

## Checks

Run before every commit:

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run python scripts/check_settings_docs.py   # settings ↔ .env.example ↔ docs/reference.md
uv run python scripts/check_links.py           # Markdown links and anchors
```

The pre-commit hooks run ruff, pyright, `uv lock`, gitleaks, the docs checks, and block
commits on `main` and files over 1 MB.

## CI

| Workflow | Runs |
|---|---|
| `ci.yml` (`lint-test`) | ruff, docs checks, pyright, pytest with Postgres, diff coverage ≥ 90 % of changed lines |
| `e2e.yml` | E2E and browser tests against the built image |
| `athena-image.yml` | Builds the image; on `main` pushes `:main` and `:sha-<commit>` |
| `release.yml` | Manual release (below) |
| `cleanup-images.yml` | Weekly: deletes old `sha-*`-only image versions |

Dependabot opens weekly grouped updates for Actions, Python packages and Docker images.

## Git workflow

- Never commit to `main`. Branch (`feat/…`, `fix/…`, `chore/…`, `docs/…`), open a pull
  request, merge with squash once CI is green.
- Commit messages and PR titles follow
  [Conventional Commits](https://www.conventionalcommits.org/) with the app as scope,
  e.g. `feat(athena): add MCP connector`.

## Releases

Versions live only in git tags `vX.Y.Z`; `pyproject.toml` stays at `0.0.0`. The image gets
the version as `APP_VERSION` (`athena.common.version.app_version()`, `dev` locally).

Release: **Actions → Release → Run workflow**, choose `patch`, `minor` or `major`. The
workflow

1. creates the tag and a GitHub Release with generated notes,
2. builds and pushes `ghcr.io/rayzerlukas/athena` with `X.Y.Z`, `X.Y`, `latest` and
   `sha-<commit>`,
3. opens a pull request in [rayzerlukas/olymp](https://github.com/rayzerlukas/olymp)
   that sets `olymp-athena`'s version and image references (`X.Y.Z@sha256:…`) with
   `scripts/update_store.py`. This needs the secret `OLYMP_STORE_TOKEN`; without it, the
   run summary shows the change to make by hand.
