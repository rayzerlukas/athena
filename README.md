# athena

Study tracker for KIT and, above all, **a source for Claude**: athena downloads course
material from ILIAS, makes it searchable page by page and exposes it to Claude as a
custom connector (MCP), so you can ask questions about your lectures and exercise sheets
in any Claude app, on your own subscription. Claude is the interface: it also tells you
which exercise sheets are open.

- **Crawler:** ILIAS courses (KIT login with TOTP), exercise sheets and their deadlines.
- **Search:** full text of every page (German and English), for Claude to read.
- **Connector:** a read-only MCP server for Claude, protected by a bearer token.
- **Admin web app** (German, works on a phone): what is due, whether athena is working,
  and setup without SSH: ILIAS login with "Login testen", modules, sheet marks, connector
  token, settings ([web-app.md](docs/athena/web-app.md)).

athena runs as Docker containers, locally or on the Umbrel home server; images are built by GitHub Actions and published to GHCR.

athena is one of the owner's self-hosted apps, collectively called "olymp"; each lives in
its own repository. Material for apollo and hephaistos waits in
[`_migrate/`](_migrate/README.md) until it has moved.

📖 **Documentation:** [docs/](docs/README.md). Open setup steps in GitHub:
[docs/github-setup.md](docs/github-setup.md).

## Status

| Milestone | Status |
|---|---|
| 1. Data model, migrations, modules managed with the CLI (`athena modules`) | done |
| 2. ILIAS crawler (KIT login with TOTP via PFERD), file index, sheet detection | done |
| 3. Text extraction and full-text search (German + English) | done |
| 4. MCP connector for Claude (search, read, modules, files, open assignments) | done |
| 5. Admin web app: dashboard, modules, sheets, settings (#88); ILIAS login, token, first start (#89); browser E2E tests (#90) | done |

## Quick start

```bash
cp .env.example .env    # ILIAS credentials, ATHENA_MCP_TOKEN (else /mcp refuses all)
mkdir -p data
docker compose up -d --build
docker compose exec athena-worker athena modules add os 123456 --name Betriebssysteme
```

The web app is then at <http://127.0.0.1:8080> (dashboard, modules, sheets, ILIAS login,
connector token, settings; with `ATHENA_ENV_FILE` set, a first start needs no `.env`
secrets: the dashboard guides through ILIAS login, modules and connector), the connector at
`http://127.0.0.1:8080/mcp` (both served by `athena-web`).

Then follow the first-start checklist in [docs/athena/operations.md](docs/athena/operations.md).

## Documentation

| Topic | Document |
|---|---|
| Running, CLI, troubleshooting | [operations.md](docs/athena/operations.md) |
| Server deployment, update, rollback | [deployment.md](docs/athena/deployment.md) |
| Settings (`ATHENA_*`) | [configuration.md](docs/athena/configuration.md) |
| ILIAS crawler and sheet detection | [ilias-crawler.md](docs/athena/ilias-crawler.md) |
| Text extraction and search | [search.md](docs/athena/search.md) |
| MCP connector and adding it to Claude | [connector.md](docs/athena/connector.md) |
| Web app: pages, first start, security | [web-app.md](docs/athena/web-app.md) |
| Database tables | [data-model.md](docs/athena/data-model.md) |

## Code layout

```
src/athena/
├── app.py           CLI (run, migrate, modules, crawl, extract, search, web, health)
├── config.py        settings (ATHENA_*)
├── modules.py       modules: list, add, remove (key, name, ILIAS refs)
├── ilias/           PFERD integration: authenticators, crawler config
├── crawl_job.py     one cycle: crawl → index → extract
├── indexer.py       files on disk → files table, sheet detection
├── extract.py       text per page → document_pages
├── search.py        full-text search, page reading
├── web.py           web process: web app at /, connector at /mcp, /health
├── webapp/          admin web app: pages, forms, jobs (templates, CSS, one script)
├── connector/       MCP server (tools) and HTTP app (auth)
├── assignments.py   open sheets
└── db/              models, sessions, Alembic migrations
```

## Repository layout

```
├── src/athena/        # the app (see "Code layout")
├── tests/             # unit/ (unit + DB), e2e/ (compose, browser), scripts/
├── backup/            # backup script used by the athena-backup service
├── docs/              # documentation
├── scripts/           # deploy, docs/settings checks, image cleanup
├── _migrate/          # apollo + hephaistos material, temporary
├── .github/workflows/ # CI, E2E, image builds, release
├── Dockerfile, docker-compose.yml, docker-compose.prod.yml, docker-compose.dev.yml
├── pyproject.toml     # dependencies, ruff, pytest, pyright, coverage
└── uv.lock
```

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync                       # install athena + dev tools into .venv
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
  with the app as scope, e.g. `feat(athena): add exercise sheet model`.
- The pre-commit hooks block commits on `main`, files > 1 MB, private keys and
  leaked tokens, and run ruff and `uv lock`.
- Dependabot opens weekly PRs for GitHub Actions, Python and Docker base images.

## Versioning & releases

athena is versioned with [SemVer](https://semver.org/), using git tags `vX.Y.Z`. The
version in `pyproject.toml` stays `0.0.0`; the tag is the single source of truth and is
passed into the image as `APP_VERSION`.

To release: **Actions → Release → Run workflow**, pick `patch` / `minor` /
`major`. The workflow tags the commit, creates a GitHub Release with notes generated
from the merged PRs, and pushes the image.

| Event | Image tags (`ghcr.io/<owner>/athena`) |
|---|---|
| Pull request | built only, not pushed |
| Merge to `main` | `main`, `sha-<commit>` |
| Release | `X.Y.Z`, `X.Y`, `latest`, `sha-<commit>` |

Build locally from the repo root: `docker build -t athena:local .`

## Deployment

The server runs released images only: [docs/athena/deployment.md](docs/athena/deployment.md).

## Rules

- No secrets in git: use `.env` (ignored) and GitHub secrets.
- No data in git: PDFs, databases and crawler output live on the server.
