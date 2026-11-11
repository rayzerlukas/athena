# Development

## Setup

Requires [uv](https://docs.astral.sh/uv/) and, for database tests, Docker (or any
Postgres ≥ 16).

```bash
uv sync                                       # install athena + dev tools into .venv
uv run pre-commit install                      # git hooks (once per clone)
docker compose -f docker-compose.dev.yml up -d # Postgres on localhost:5432 (+ athena_test DB),
                                               # project athena-dev, separate from docker-compose.yml
cp .env.example .env                           # local settings, never committed
```

## Everyday commands

```bash
uv run pytest                    # all tests (DB tests skip without ATHENA_TEST_DATABASE_URL)
uv run ruff check . && uv run ruff format --check .
uv run pyright                   # type check
uv run python -m athena --help   # athena CLI
uv add <dep>                     # add a dependency (commit uv.lock)
```

Database tests use `ATHENA_TEST_DATABASE_URL`, read from the environment or, if not set
there, from `.env` in the repository root (`.env.example` already contains the value for
`docker-compose.dev.yml`). That database is wiped on every run. Without it the database
tests are skipped; pytest lists every skipped test with its reason at the end of the run
(`-rs` in the pytest options), so check that summary if the test count looks low.

End-to-end tests build the images and start the whole stack with Docker Compose
(project `athena-e2e`, ports 18080/18081, separate volumes):

```bash
uv run pytest tests/e2e
```

Run them for every change that affects how the apps start, talk to each other or are
configured. Details: [quality.md](quality.md).
Test file names must be unique across the repo (`test_athena_*.py`, `test_scripts_*.py`).

### Database migrations (athena)

Models live in `src/athena/db/models.py`. After changing them, from the repository root:

```bash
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

athena has its own [SemVer](https://semver.org/) version, stored only in git tags
`vX.Y.Z`. The version in `pyproject.toml` stays `0.0.0`. The version reaches the app as
`APP_VERSION` at image build time (`athena.common.version.app_version()`, `dev` locally).

Release: **Actions → Release → Run workflow**, choose `patch` / `minor` / `major`.

After the image is pushed, the workflow's `store` job reads the image's index digest and
opens a pull request in the public Umbrel app store
[`rayzerlukas/olymp`](https://github.com/rayzerlukas/olymp) that sets `olymp-athena`'s
`version` and image references (`ghcr.io/<owner>/athena:X.Y.Z@sha256:…`), using
`scripts/update_store.py`. It needs the secret `OLYMP_STORE_TOKEN`
([github-setup.md](github-setup.md)); without it, the job prints the change to make by hand
in the run summary.

| Event | Image tags (`ghcr.io/<owner>/athena`) |
|---|---|
| Pull request | built, not pushed |
| Merge to `main` | `main`, `sha-<commit>` |
| Release | `X.Y.Z`, `X.Y`, `latest`, `sha-<commit>` |

## Image cleanup

`cleanup-images.yml` runs weekly and deletes old `sha-*`-only image versions from GHCR
(see [quality.md](quality.md#maintenance)). It can also be started by hand (dry run by
default). For deletions to work, the package `athena` must grant
this repository **Admin** access: *Package settings → Manage Actions access*.

## A new app

Every app gets its own private repository ([decisions.md](decisions.md)). Start from a copy
of this repository's scaffolding (CI, pre-commit, docs and settings checks, Dockerfile,
Release workflow) and keep the minimum bar: tests, lint and types in CI and required on
`main`, secret scan, backups, money integrations read-only.
