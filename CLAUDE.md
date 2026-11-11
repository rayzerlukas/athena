# athena – notes for Claude

athena: study tracker for KIT, one app in its own repository (Python 3.13, uv).
"olymp" is the name for all of the owner's self-hosted apps; each has its own private
repository (`docs/decisions.md`). This repository is being renamed `olymp` → `athena`
(#53); until then the code lives in `athena/`.
The owner communicates in German; code, comments, commit messages and docs are in English.

## Structure
- `athena/` – study tracker (ILIAS crawler, deadlines, Telegram, MCP connector, status page).
  Static semester definitions live in `athena/semesters/*.yaml`; dynamic state goes in the database.
  ILIAS access goes through PFERD (pinned exact version, used as a library via
  `athena/ilias/`); keep PFERD-specific code inside that package. Tests must never
  hit the real ILIAS. The MCP connector (`athena/connector/`, mcp SDK 2.x `MCPServer`)
  is read-only and protected by a bearer token; Claude is used via the owner's
  subscription, never via the API.
- `athena.common` – settings base class (`BaseAppSettings`, env prefix `ATHENA_`), logging,
  version. Formerly the shared library of the monorepo.
- `_migrate/` – apollo and hephaistos material waiting to move to their own repositories
  (#52, #54). Not built, tested or deployed; don't change it except to move it out.

Entry point `python -m athena`; tests in `athena/tests/` and `tests/` (E2E, scripts);
`athena/Dockerfile`.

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
(e.g. `test_athena_*.py`), since tests use pytest's default import mode.

## Conventions
- Dependencies: add with `uv add --package athena <dep>`; commit `uv.lock`.
- The Dockerfile is built from the repo root (`docker build -f athena/Dockerfile .`).
- Never commit secrets (`.env`) or data (PDFs, databases); `.gitignore` blocks `*.pdf`.
- Keep it simple: asyncio + APScheduler, Postgres (also as job queue), no Redis/Celery/K8s.
- Integrations that touch money (IBKR) are read-only. Never add order placement.

## Git workflow
- Never commit or push to `main`. Work on a branch (`feat/...`, `fix/...`) and open a PR.
- Commit messages and PR titles: Conventional Commits with the app as scope,
  e.g. `feat(athena): add exercise sheet model`.
- Releases are made with the `Release` workflow (manual), never by editing versions
  by hand. Versions live only in git tags `athena-vX.Y.Z`; read them via
  `athena.common.version.app_version()`.
