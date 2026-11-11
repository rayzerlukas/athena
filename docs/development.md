# Development

## Setup

Requires [uv](https://docs.astral.sh/uv/) and, for database tests, Docker (or any
Postgres ≥ 16).

```bash
uv sync --all-packages                         # install all workspace members + dev tools
uv run pre-commit install                      # git hooks (once per clone)
docker compose -f docker-compose.dev.yml up -d # Postgres on localhost:5432 (+ athena_test DB),
                                               # project olymp-dev, separate from docker-compose.yml
cp .env.example .env                           # local settings, never committed
```

## Everyday commands

```bash
uv run pytest                    # all tests (DB tests skip without ATHENA_TEST_DATABASE_URL)
uv run ruff check . && uv run ruff format --check .
uv run pyright                   # type check
uv run python -m athena --help   # athena CLI
uv add --package athena <dep>    # add a dependency to one app (commit uv.lock)
```

Database tests use `ATHENA_TEST_DATABASE_URL`, read from the environment or, if not set
there, from `.env` in the repository root (`.env.example` already contains the value for
`docker-compose.dev.yml`). That database is wiped on every run. Without it the database
tests are skipped; pytest lists every skipped test with its reason at the end of the run
(`-rs` in the pytest options), so check that summary if the test count looks low.

End-to-end tests build the images and start the whole stack with Docker Compose
(project `olymp-e2e`, ports 18080/18081, separate volumes):

```bash
uv run pytest tests/e2e
```

Run them for every change that affects how the apps start, talk to each other or are
configured. Details: [quality.md](quality.md).
Test file names must be unique across the repo (`test_<app>_*.py`).

### Database migrations (athena)

Models live in `athena/src/athena/db/models.py`. After changing them:

```bash
cd athena
ATHENA_DATABASE_URL=postgresql+asyncpg://athena:athena@localhost:5432/athena \
  uv run alembic revision --autogenerate -m "describe the change"
```

Review the generated file, then run the tests: `test_migrations_match_models` fails if
models and migrations disagree. Migrations run automatically when the worker starts.

## Quality checks

What is checked locally, on every pull request, nightly and after deployment, and where
each check lives: [quality.md](quality.md).

## GitHub settings

Branch rules, required checks, package permissions and other settings that must be set in
the GitHub UI: [github-setup.md](github-setup.md).

## Git workflow

- `main` is protected: no direct pushes; every change is a pull request with green CI,
  merged with **squash**.
- Branches: `feat/…`, `fix/…`, `chore/…`, `docs/…`.
- Commit messages and PR titles: [Conventional Commits](https://www.conventionalcommits.org/)
  with the app as scope, e.g. `feat(athena): add MCP connector`.
- Pre-commit hooks block commits on `main`, files > 1 MB, private keys and leaked
  tokens (gitleaks), and run ruff and `uv lock`.
- Dependabot opens weekly grouped PRs for Actions, Python packages and Docker images.
- Behaviour, configuration or setup changes update the docs in the same PR.

## Versioning and releases

Each app has its own [SemVer](https://semver.org/) version, stored only in git tags
`<app>-vX.Y.Z`. `pyproject.toml` versions stay `0.0.0`. The version reaches the app as
`APP_VERSION` at image build time (`olymp_shared.version.app_version()`, `dev` locally).

Release: **Actions → Release → Run workflow**, choose app and `patch` / `minor` / `major`.

| Event | Image tags (`ghcr.io/<owner>/olymp-<app>`) |
|---|---|
| Pull request | built, not pushed |
| Merge to `main` | `main`, `sha-<commit>` |
| Release | `X.Y.Z`, `X.Y`, `latest`, `sha-<commit>` |

## Image cleanup

`cleanup-images.yml` runs weekly and deletes old `sha-*`-only image versions from GHCR
(see [quality.md](quality.md#maintenance)). It can also be started by hand (dry run by
default). For deletions to work, each package (`olymp-athena`, `olymp-apollo`) must grant
this repository **Admin** access: *Package settings → Manage Actions access*.

## Adding a new app

1. Create `<app>/` with `pyproject.toml`, `src/<app>/`, `tests/`, `Dockerfile`.
2. Add it to `[tool.uv.workspace]` and the pytest `testpaths` in the root `pyproject.toml`.
3. Copy its `pyproject.toml` in the dependency stage of every Dockerfile.
4. Add `.github/workflows/<app>-image.yml` and the app to the Release workflow's choices.
