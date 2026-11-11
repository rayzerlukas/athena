# olymp – notes for Claude

Personal monorepo (uv workspace, Python 3.13) with two apps and a shared library.
The owner communicates in German; code, comments, commit messages and docs are in English.

## Structure
- `apollo/` – stock watcher / news bot (Claude API, Telegram). Currently a skeleton;
  the existing code lives in the separate `APOLLO` repo and will be migrated here later.
- `athena/` – study tracker (ILIAS crawler, deadlines, attendance, Telegram, MCP connector).
  Static semester definitions live in `athena/semesters/*.yaml`; dynamic state goes in the database.
  ILIAS access goes through PFERD (pinned exact version, used as a library via
  `athena/ilias/`); keep PFERD-specific code inside that package. Tests must never
  hit the real ILIAS. The MCP connector (`athena/connector/`, mcp SDK 2.x `MCPServer`)
  is read-only and protected by a bearer token; Claude is used via the owner's
  subscription, never via the API.
- `hephaistos/` – automated development pipeline; currently only a design document
  (`hephaistos/README.md`). Implement it phase by phase as described there.
- `shared/` – package `olymp_shared`, used by all apps. Put code here only when at least
  two apps need it.

Each app: `src/<app>/` (entry point `python -m <app>`), `tests/`, `Dockerfile`, own `pyproject.toml`.
Settings classes extend `olymp_shared.config.BaseAppSettings` with an app-specific env prefix.

## Documentation
`docs/` holds the documentation (index: `docs/README.md`); app READMEs link into it.
Every change in behaviour, configuration (new settings → `docs/athena/configuration.md`
and `.env.example`), CLI or setup updates the docs in the same PR; `scripts/check_settings_docs.py`
and `scripts/check_links.py` enforce settings docs and links.

## Quality
Checks and where tests belong: `docs/quality.md`. Every bug found in real use gets a
regression test in the earliest layer that would have caught it. Run the end-to-end tests
(`uv run pytest tests/e2e`, needs Docker) for changes to startup, configuration, Compose,
Dockerfiles or the interaction between worker, connector and bot.

## Commands
```bash
uv sync --all-packages
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```
Run all four before committing (the pre-commit hooks do this automatically
after `uv run pre-commit install`). Test file names must be unique across the repo
(e.g. `test_apollo_*.py`), since tests use pytest's default import mode.

## Conventions
- Dependencies: add with `uv add --package <app> <dep>`; commit `uv.lock`.
- Dockerfiles are built from the repo root. When adding a new workspace member,
  copy its `pyproject.toml` in every Dockerfile's dependency stage and add it to
  `[tool.uv.workspace]`, the pytest `testpaths` and a `<app>-image.yml` workflow.
- Never commit secrets (`.env`) or data (PDFs, databases); `.gitignore` blocks `*.pdf`.
- Keep it simple: asyncio + APScheduler, Postgres (also as job queue), no Redis/Celery/K8s.
- Integrations that touch money (IBKR) are read-only. Never add order placement.

## Git workflow
- Never commit or push to `main`. Work on a branch (`feat/...`, `fix/...`) and open a PR.
- Commit messages and PR titles: Conventional Commits with the app as scope,
  e.g. `feat(athena): add exercise sheet model`.
- Releases are made with the `Release` workflow (manual), never by editing versions
  by hand. Versions live only in git tags `<app>-vX.Y.Z`; read them via
  `olymp_shared.version.app_version()`.
