# athena

Study tracker for KIT and, above all, **a source for Claude**: athena downloads course
material from ILIAS, makes it searchable page by page and exposes it to Claude as a
custom connector (MCP), so you can ask questions about your lectures and exercise sheets
in any Claude app, on your own subscription. Claude is the interface: it also tells you
which exercise sheets are open.

- **Crawler:** ILIAS courses (KIT login with TOTP), exercise sheets, their deadlines and
  your own submissions.
- **Search:** full text of every page (German and English), for Claude to read.
- **Connector:** a read-only MCP server for Claude, protected by a bearer token.
- **Admin web app** (German, works on a phone): what is due, whether athena is working,
  and setup without SSH: ILIAS login with "Login testen", modules, sheet marks, connector
  token, settings.

athena runs as Docker containers, locally or on an Umbrel home server; images are built
by GitHub Actions and published to GHCR (`ghcr.io/rayzerlukas/athena`). It is one of the
self-hosted apps collectively called "olymp", each in its own repository. Material for
apollo and hephaistos waits in [`_migrate/`](_migrate/README.md) until it has moved.

📖 **Documentation:** [docs/](docs/README.md).

## Quick start

```bash
cp .env.example .env    # ILIAS credentials, ATHENA_MCP_TOKEN (else /mcp refuses all)
mkdir -p data
docker compose up -d --build
docker compose exec athena-worker athena modules add os 123456 --name Betriebssysteme
```

`athena-web` then serves the web app at <http://127.0.0.1:8080> and the connector at
`http://127.0.0.1:8080/mcp`. Continue with the first-start checklist in
[operations.md](docs/athena/operations.md#first-start-checklist); on a server, follow
[deployment.md](docs/athena/deployment.md).

## Development

Requires [uv](https://docs.astral.sh/uv/); database tests need Postgres
(`docker compose -f docker-compose.dev.yml up -d`).

```bash
uv sync                       # install athena + dev tools into .venv
uv run pre-commit install     # once per clone: enables the git hooks
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

Setup, git workflow and releases: [development.md](docs/development.md); checks:
[quality.md](docs/quality.md); code layout:
[architecture.md](docs/architecture.md#code-layout).

## Rules

- No secrets in git: use `.env` (ignored) and GitHub secrets.
- No data in git: PDFs, databases and crawler output live on the server.
