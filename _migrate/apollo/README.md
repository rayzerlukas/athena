# apollo – parked material

apollo is the stock watcher and news bot: it watches the portfolio, analyses news and
filings with Claude, checks investment theses and alerts via Telegram. Its code lives in
the separate `APOLLO` repository; this directory holds what the olymp monorepo had for it
(#52).

## Contents

| Path | What |
|---|---|
| `app/` | the skeleton from the monorepo: `src/apollo` (settings with prefix `APOLLO_`, `main()` with logging), a smoke test, Dockerfile, `pyproject.toml` (still referring to the workspace package `olymp-shared`) |
| `olymp_shared/` | copy of the former shared library: `BaseAppSettings` (env prefix, `.env`, `<PREFIX>ENV_FILE`, empty values = unset), structlog setup (JSON in containers, HTTP client loggers kept at WARNING so bot tokens never appear in logs), `app_version()` from `APP_VERSION` |

## From the monorepo docs

- **Settings** (`.env.example`): `APOLLO_LOG_LEVEL=INFO`, `APOLLO_LOG_JSON=false`,
  `APOLLO_HEALTHCHECK_URL=`.
- **Rule (CLAUDE.md):** integrations that touch money (IBKR) are read-only. Never add order
  placement.
- **Claude:** apollo was described as using the Claude API for news analysis (athena uses
  Claude only through the owner's subscription via its connector). Decide this again in
  the apollo repository.
- **Decision – TypeScript frontends on a Python JSON API** (athena `docs/decisions.md`):
  apollo's dashboards (charts, portfolio, live data) are the main reason for it; layout
  `apollo/web/`, React + Vite + TypeScript, API types generated from OpenAPI.
- **Decision – Umbrel as the home server:** released images from GHCR, Umbrel app
  definitions in a separate app-store repository later.
- **Images and releases** (old layout): `ghcr.io/rayzerlukas/olymp-apollo`, tags
  `apollo-vX.Y.Z`; in its own repository simply `vX.Y.Z` and `ghcr.io/rayzerlukas/apollo`.
  The GHCR package `olymp-apollo` can be deleted once unused.

## Standard to take over from athena

Copy and adapt from the athena repository:
- CI: ruff, pyright, pytest with Postgres, diff coverage ≥ 90 %, docs and settings checks
- pre-commit: gitleaks, ruff, `uv lock`, pyright
- image build and Release workflows, Dependabot
- `docs/` (quality, decisions, configuration, operations, deployment with backups and
  health checks)
- `CLAUDE.md`

Minimum bar for every repository:
- tests, lint and types in CI and required on `main`
- secret scan
- backups for state that can't be recreated
- money integrations read-only
