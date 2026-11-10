# olymp

Monorepo for my self-hosted projects. Everything runs as Docker containers on an
Umbrel home server; images are built by GitHub Actions and published to GHCR.

| App | Purpose |
|---|---|
| [`apollo/`](apollo/) | Stock watcher and news bot: watches my portfolio, analyses news and filings with Claude, checks investment theses, alerts via Telegram. |
| [`athena/`](athena/) | Study tracker: crawls ILIAS for lectures and exercise sheets, tracks attendance, submissions and deadlines, Telegram bot, Claude connector (MCP) for questions about course material. |
| [`shared/`](shared/) | Shared building blocks (`olymp_shared`): config, logging, later Telegram and Claude clients. |

## Layout

```
olymp/
├── apollo/            # app: src/apollo, tests, Dockerfile
├── athena/            # app: src/athena, tests, Dockerfile, semesters/*.yaml
├── shared/            # library used by all apps
├── .github/workflows/ # CI (lint + tests) and image builds
├── pyproject.toml     # uv workspace root, ruff + pytest config
└── uv.lock
```

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-packages        # install everything into .venv
uv run pytest                 # tests
uv run ruff check .           # lint
uv run ruff format .          # format
uv run python -m apollo       # run an app locally
```

Configuration comes from environment variables or a local `.env`
(see [`.env.example`](.env.example)). Each app uses its own prefix (`APOLLO_`, `ATHENA_`).

## Build & deploy

- `CI` runs lint and tests on every push and pull request.
- `apollo image` / `athena image` build the app's Docker image when the app,
  `shared/` or the lockfile change. On `main` the image is pushed to
  `ghcr.io/<owner>/olymp-<app>` with the tags `latest` and `sha-<commit>`.
- Build locally from the repo root: `docker build -f apollo/Dockerfile .`
- Deployment to the Umbrel happens through a separate public app-store repo
  that only contains the app definitions (no code).

## Rules

- No secrets in git: use `.env` (ignored) and GitHub secrets.
- No data in git: PDFs, databases and crawler output live on the server.
