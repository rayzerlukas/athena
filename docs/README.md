# Documentation

| Document | Contents |
|---|---|
| [architecture.md](architecture.md) | How the pieces fit together: repo, CI/CD, server, data flow |
| [development.md](development.md) | Local setup, tests, git workflow, releases |
| [github-setup.md](github-setup.md) | ✅ Checklist: GitHub settings to click (branch rules, packages, GitHub Pro) |
| [quality.md](quality.md) | Quality checks: what is verified, where the checks live, when they run |
| [decisions.md](decisions.md) | Key technical decisions and why they were made |
| [../hephaistos/README.md](../hephaistos/README.md) | hephaistos: design of the automated development pipeline and its orchestrator |

## athena (study tracker)

| Document | Contents |
|---|---|
| [athena/operations.md](athena/operations.md) | Running athena locally or on the server, first start, troubleshooting |
| [athena/deployment.md](athena/deployment.md) | Server: install, first start, update and rollback with released images |
| [athena/configuration.md](athena/configuration.md) | All settings (`ATHENA_*` environment variables) |
| [athena/semester-files.md](athena/semester-files.md) | Reference for the semester YAML files |
| [athena/ilias-crawler.md](athena/ilias-crawler.md) | KIT login, crawling, file index, exercise-sheet detection |
| [athena/search.md](athena/search.md) | Text extraction and full-text search |
| [athena/connector.md](athena/connector.md) | MCP connector: tools, security, adding it to Claude |
| [athena/status-page.md](athena/status-page.md) | Status page in the browser: open sheets, last crawl, search |
| [athena/telegram.md](athena/telegram.md) | Telegram bot: `/offen`, `/abgabe`, `/semester`, daily message, alerts |
| [athena/data-model.md](athena/data-model.md) | Database tables and what writes them |

Keep these documents in sync with the code: a change in behaviour, configuration or
setup comes with a docs update in the same pull request.
