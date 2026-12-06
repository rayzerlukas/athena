# athena

athena is a study tracker for KIT that gives Claude read-only access to your course
material.

- **Crawler:** downloads your ILIAS courses (KIT login with TOTP), exercise sheets, their
  deadlines and your own submissions.
- **Search:** extracts the text of every page and the outline of every PDF, searchable in
  German and English.
- **Connector:** a read-only MCP server, protected by a bearer token. Claude searches and
  reads your material and lists open exercise sheets, in any Claude app.
- **Web app:** shows what is due and whether athena is working, and manages the ILIAS
  login, modules, sheet marks, the connector token and settings.

## Install

athena runs as an [Umbrel](https://umbrel.com) app from the community app store
[rayzerlukas/olymp](https://github.com/rayzerlukas/olymp):

1. In umbrelOS, open **App Store → ⋯ → Community App Stores** and add
   `https://github.com/rayzerlukas/olymp`.
2. Open the store and install **athena**.
3. Continue with [docs/setup.md](docs/setup.md).

## Documentation

| Document | Contents |
|---|---|
| [setup.md](docs/setup.md) | First start, connecting Claude, updates, backups, troubleshooting |
| [reference.md](docs/reference.md) | Settings, connector tools, CLI, HTTP endpoints |
| [how-it-works.md](docs/how-it-works.md) | Processes, crawler, extraction and search, deadlines, jobs |
| [development.md](docs/development.md) | Local setup, tests, checks, releases |
