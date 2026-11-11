# athena (olymp)

Study tracker for KIT and, above all, a source for Claude: athena crawls ILIAS, makes
lecture material searchable page by page, exposes it to Claude as an MCP connector (on the
owner's subscription) and runs a Telegram bot for open assignments and deadlines. It runs
as Docker containers, locally or on the Umbrel home server; images are built by GitHub
Actions and published to GHCR.

This repository is being renamed from `olymp` to `athena` (#53): "olymp" is the name for
all of the owner's self-hosted apps, each in its own repository. Material for apollo and
hephaistos waits in [`_migrate/`](_migrate/README.md) until it has moved.

📖 **Documentation:** [docs/](docs/README.md), app overview in [athena/README.md](athena/README.md).
Open setup steps in GitHub: [docs/github-setup.md](docs/github-setup.md).

## Layout

```
├── athena/            # src/athena, tests, Dockerfile, semesters/, backup/
├── docs/              # documentation
├── scripts/           # deploy, docs/settings checks, image cleanup
├── tests/             # E2E (compose) and script tests
├── _migrate/          # apollo + hephaistos material, temporary
├── .github/workflows/ # CI, E2E, image builds, release
├── docker-compose.yml, docker-compose.prod.yml, docker-compose.dev.yml
├── pyproject.toml     # uv workspace root, ruff, pytest, pyright, coverage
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
uv run python -m athena --help
```

Database tests need Postgres. Start it with
`docker compose -f docker-compose.dev.yml up -d` and copy `.env.example` to `.env`;
without `ATHENA_TEST_DATABASE_URL` those tests are skipped (CI always runs them).

Configuration comes from environment variables or a local `.env`
(see [`.env.example`](.env.example)) with the prefix `ATHENA_`.

## Git workflow

- `main` is protected: no direct pushes, every change goes through a pull request
  that needs a green `CI` check. Merge with **squash**.
- Branch names: `feat/...`, `fix/...`, `chore/...`, `docs/...`.
- Commit / PR titles follow [Conventional Commits](https://www.conventionalcommits.org/)
  with the app as scope, e.g. `feat(athena): parse semester yaml`.
- The pre-commit hooks block commits on `main`, files > 1 MB, private keys and
  leaked tokens, and run ruff and `uv lock`.
- Dependabot opens weekly PRs for GitHub Actions, Python and Docker base images.

## Versioning & releases

athena is versioned with [SemVer](https://semver.org/), using git tags `athena-vX.Y.Z`
(simply `vX.Y.Z` after the rename, #53). The version in `pyproject.toml` stays `0.0.0`;
the tag is the single source of truth and is passed into the image as `APP_VERSION`.

To release: **Actions → Release → Run workflow**, pick `patch` / `minor` /
`major`. The workflow tags the commit, creates a GitHub Release with notes generated
from the merged PRs, and pushes the image.

| Event | Image tags (`ghcr.io/<owner>/olymp-<app>`) |
|---|---|
| Pull request | built only, not pushed |
| Merge to `main` | `main`, `sha-<commit>` |
| Release | `X.Y.Z`, `X.Y`, `latest`, `sha-<commit>` |

Build locally from the repo root: `docker build -f athena/Dockerfile .`

## Deployment

The server runs released images only: [docs/athena/deployment.md](docs/athena/deployment.md).

## Rules

- No secrets in git: use `.env` (ignored) and GitHub secrets.
- No data in git: PDFs, databases and crawler output live on the server.
