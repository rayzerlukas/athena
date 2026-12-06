# Documentation

## Using and running athena

| Document | Contents |
|---|---|
| [athena/operations.md](athena/operations.md) | Running athena (Compose or uv), first start, modules, CLI, jobs, health checks, backups, troubleshooting |
| [athena/deployment.md](athena/deployment.md) | Server: install, Tailscale, update and rollback with released images |
| [athena/configuration.md](athena/configuration.md) | All settings (`ATHENA_*` environment variables), live settings |
| [athena/web-app.md](athena/web-app.md) | Admin web app: pages, first start, access and CSRF protection |
| [athena/connector.md](athena/connector.md) | MCP connector: tools, crawl health, security, adding it to Claude |

## How athena works

| Document | Contents |
|---|---|
| [architecture.md](architecture.md) | Processes, data flow, code layout, security model |
| [athena/ilias-crawler.md](athena/ilias-crawler.md) | KIT login, crawling, exercise-sheet detection, deadlines, submissions |
| [athena/search.md](athena/search.md) | Text extraction, outlines, full-text search and ranking |
| [athena/data-model.md](athena/data-model.md) | Database tables and what writes them |
| [decisions.md](decisions.md) | Key technical decisions and why they were made |

## Working on athena

| Document | Contents |
|---|---|
| [development.md](development.md) | Local setup, tests, migrations, git workflow, releases |
| [quality.md](quality.md) | Checks: what is verified, where the checks live, when they run |
| [github-setup.md](github-setup.md) | GitHub settings that can't live in the repository |

Keep these documents in sync with the code: a change in behaviour, configuration or
setup comes with a docs update in the same pull request.
