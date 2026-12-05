# athena – notes for Claude

athena: study tracker for KIT, one app in its own repository (Python 3.13, uv).
"olymp" is the name for all of the owner's self-hosted apps; each has its own private
repository (`docs/decisions.md`). The public repository `rayzerlukas/olymp` is the Umbrel
community app store: manifests and compose files only.
The owner communicates in German; code, comments, commit messages and docs are in English.

## Structure
- `src/athena/` – study tracker (ILIAS crawler, deadlines, MCP connector, admin web app).
  Everything lives in the database: modules (key, name, ILIAS refs; no semesters) are managed
  with `athena modules list|add|remove`, the rest is written by the crawler.
  ILIAS access goes through PFERD (pinned exact version, used as a library via
  `src/athena/ilias/`); keep PFERD-specific code inside that package. Tests must never
  hit the real ILIAS. The MCP connector (`src/athena/connector/`, mcp SDK 2.x `MCPServer`)
  is read-only and protected by a bearer token; Claude is used via the owner's
  subscription, never via the API. One process, `athena web` (`src/athena/web.py`), serves
  the web app at `/` (`src/athena/webapp/`: server-rendered Starlette + Jinja2, German
  texts, POST forms with CSRF protection, every change logged in `events` with source
  `web`), the connector at `/mcp` (token checked for `/mcp*` only) and `/health`; the web
  app has no auth of its own (Umbrel login) and must never be public. It writes settings
  only through `live_config.save` and never contacts ILIAS (jobs for the worker).
  The web process never contacts ILIAS: it queues jobs in Postgres (`jobs.py`), the worker
  (`worker.py`) runs them. Live settings and secrets go into `ATHENA_ENV_FILE`
  (`env_file.py`, `live_config.py`), never into the database.
- `athena.common` – settings base class (`BaseAppSettings`, env prefix `ATHENA_`), logging,
  version. Formerly the shared library of the monorepo.
- `_migrate/` – apollo and hephaistos material waiting to move to their own repositories
  (#52, #54). Not built, tested or deployed; don't change it except to move it out.

Entry point `python -m athena`; unit and DB tests in `tests/unit/`, E2E in `tests/e2e/`,
script tests in `tests/scripts/`. `Dockerfile` and `backup/` (backup script) sit at
the root.

## Documentation
`docs/` holds the documentation (index: `docs/README.md`); app READMEs link into it.
Every change in behaviour, configuration (new settings → `docs/athena/configuration.md`
and `.env.example`), CLI or setup updates the docs in the same PR; `scripts/check_settings_docs.py`
and `scripts/check_links.py` enforce settings docs and links.

## Quality
Checks and where tests belong: `docs/quality.md`. Every bug found in real use gets a
regression test in the earliest layer that would have caught it. Run the end-to-end tests
(`uv run pytest tests/e2e`, needs Docker) for changes to startup, configuration, Compose,
Dockerfiles or the interaction between worker and the web process (connector, web app).

## Commands
```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```
Run all four before committing (the pre-commit hooks do this automatically
after `uv run pre-commit install`). Test file names must be unique across the repo
(e.g. `test_athena_*.py`), since tests use pytest's default import mode.

## Conventions
- Dependencies: add with `uv add <dep>`; commit `uv.lock`.
- Build the image from the repo root: `docker build -t athena:local .`.
- Never commit secrets (`.env`) or data (PDFs, databases); `.gitignore` blocks `*.pdf`.
- Keep it simple: asyncio + APScheduler, Postgres (also as job queue), no Redis/Celery/K8s.
- Integrations that touch money (IBKR) are read-only. Never add order placement.

## Git workflow
- Never commit or push to `main`. Work on a branch (`feat/...`, `fix/...`) and open a PR.
- Commit messages and PR titles: Conventional Commits with the app as scope,
  e.g. `feat(athena): add exercise sheet model`.
- Releases are made with the `Release` workflow (manual), never by editing versions
  by hand. Versions live only in git tags `vX.Y.Z`; read them via
  `athena.common.version.app_version()`.
