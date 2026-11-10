# olymp – notes for Claude

Personal monorepo (uv workspace, Python 3.13) with two apps and a shared library.
The owner communicates in German; code, comments, commit messages and docs are in English.

## Structure
- `apollo/` – stock watcher / news bot (Claude API, Telegram). Currently a skeleton;
  the existing code lives in the separate `APOLLO` repo and will be migrated here later.
- `athena/` – study tracker (ILIAS crawler, deadlines, attendance, Telegram, MCP connector).
  Static semester definitions live in `athena/semesters/*.yaml`; dynamic state goes in the database.
- `shared/` – package `olymp_shared`, used by all apps. Put code here only when at least
  two apps need it.

Each app: `src/<app>/` (entry point `python -m <app>`), `tests/`, `Dockerfile`, own `pyproject.toml`.
Settings classes extend `olymp_shared.config.BaseAppSettings` with an app-specific env prefix.

## Commands
```bash
uv sync --all-packages
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
Run all three before committing. Test file names must be unique across the repo
(e.g. `test_apollo_*.py`), since tests use pytest's default import mode.

## Conventions
- Dependencies: add with `uv add --package <app> <dep>`; commit `uv.lock`.
- Dockerfiles are built from the repo root. When adding a new workspace member,
  copy its `pyproject.toml` in every Dockerfile's dependency stage and add it to
  `[tool.uv.workspace]`, the pytest `testpaths` and a `<app>-image.yml` workflow.
- Never commit secrets (`.env`) or data (PDFs, databases); `.gitignore` blocks `*.pdf`.
- Keep it simple: asyncio + APScheduler, Postgres (also as job queue), no Redis/Celery/K8s.
- Integrations that touch money (IBKR) are read-only. Never add order placement.
