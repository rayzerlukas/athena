# olymp

Monorepo for my self-hosted projects. Everything runs as Docker containers, locally or
on an Umbrel home server; images are built by GitHub Actions and published to GHCR.

📖 **Documentation:** [docs/](docs/README.md): architecture, development, decisions and
detailed guides per app. Open setup steps in GitHub: [docs/github-setup.md](docs/github-setup.md).

| App | Purpose |
|---|---|
| [`apollo/`](apollo/) | Stock watcher and news bot: watches my portfolio, analyses news and filings with Claude, checks investment theses, alerts via Telegram. |
| [`athena/`](athena/) | Study tracker and source for Claude: crawls KIT ILIAS, makes lecture material searchable, exposes it to Claude as an MCP connector; Telegram bot for open assignments and submissions. |
| [`hephaistos/`](hephaistos/) | Automated development pipeline (design only): an orchestrator on the home server takes ideas (issues, Telegram) through spec, implementation, independent validation, gated merge and release, with Claude agents on the subscription. |
| [`shared/`](shared/) | Shared building blocks (`olymp_shared`): config, logging, later Telegram and Claude clients. |

## Layout

```
olymp/
├── apollo/            # app: src/apollo, tests, Dockerfile
├── athena/            # app: src/athena, tests, Dockerfile, semesters/*.yaml
├── hephaistos/        # automated dev pipeline (design document for now)
├── shared/            # library used by all apps
├── docs/              # documentation
├── .github/workflows/ # CI (lint + tests) and image builds
├── docker-compose.yml # run athena locally as containers
├── docker-compose.dev.yml # Postgres for development and tests
├── pyproject.toml     # uv workspace root, ruff + pytest config
└── uv.lock
```

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-packages        # install everything into .venv
uv run pre-commit install     # once per clone: enables the git hooks
uv run pytest                 # tests
uv run ruff check .           # lint
uv run ruff format .          # format
uv run python -m apollo       # run an app locally
```

Database tests need Postgres. Start it with
`docker compose -f docker-compose.dev.yml up -d` and copy `.env.example` to `.env`;
without `ATHENA_TEST_DATABASE_URL` those tests are skipped (CI always runs them).

Configuration comes from environment variables or a local `.env`
(see [`.env.example`](.env.example)). Each app uses its own prefix (`APOLLO_`, `ATHENA_`).

## Git workflow

- `main` is protected: no direct pushes, every change goes through a pull request
  that needs a green `CI` check. Merge with **squash**.
- Branch names: `feat/...`, `fix/...`, `chore/...`, `docs/...`.
- Commit / PR titles follow [Conventional Commits](https://www.conventionalcommits.org/)
  with the app as scope, e.g. `feat(athena): parse semester yaml`, `fix(apollo): ...`.
- The pre-commit hooks block commits on `main`, files > 1 MB, private keys and
  leaked tokens, and run ruff and `uv lock`.
- Dependabot opens weekly PRs for GitHub Actions, Python and Docker base images.

## Versioning & releases

Each app is versioned independently with [SemVer](https://semver.org/), using git tags
`<app>-vX.Y.Z` (e.g. `apollo-v1.4.0`). The version in `pyproject.toml` stays `0.0.0`;
the tag is the single source of truth and is passed into the image as `APP_VERSION`.

To release: **Actions → Release → Run workflow**, pick the app and `patch` / `minor` /
`major`. The workflow tags the commit, creates a GitHub Release with notes generated
from the merged PRs, and pushes the image.

| Event | Image tags (`ghcr.io/<owner>/olymp-<app>`) |
|---|---|
| Pull request | built only, not pushed |
| Merge to `main` | `main`, `sha-<commit>` |
| Release | `X.Y.Z`, `X.Y`, `latest`, `sha-<commit>` |

Build locally from the repo root: `docker build -f apollo/Dockerfile .`

## Deployment

The Umbrel runs released images only. A separate public app-store repo holds the
Umbrel app definitions (no code) and pins each app to an exact release version.
Updating that repo is the deploy step.

## Rules

- No secrets in git: use `.env` (ignored) and GitHub secrets.
- No data in git: PDFs, databases and crawler output live on the server.
