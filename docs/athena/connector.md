# MCP connector

The connector makes athena a source for Claude: in any Claude chat (web, desktop,
mobile) Claude can search and read your course material and look up open assignments.
It runs on your **Claude subscription**; no API key or per-token costs are involved.

## Tools

All tools are read-only (`readOnlyHint`).

| Tool | Arguments | Returns |
|---|---|---|
| `search_documents` | `query`, `module?`, `semester?`, `limit?` (1-50, default 10), `include_submissions?` (own uploads, default no) | Ranked page hits: `file_id`, `path`, `page`, `page_count`, `module`, `snippet`, `other_pages` (further matching pages of the same file), `chapter` (outline entry of the page); see [ranking](search.md#ranking) |
| `read_document` | `file_id`, `first_page?` (default 1), `last_page?` | Page texts, at most `ATHENA_MCP_MAX_PAGES` per call, plus a `note` telling Claude how to continue |
| `exam_tasks` | `module`, `topic?`, `semester?`, `limit?` | Tasks of past exams (exam pages, solution pages, related lecture pages with chapter), optionally only those matching a topic; see [past exams](search.md#past-exams) |
| `exam_tasks_for_lecture` | `file_id`, `first_page?`, `last_page?` | Past exam tasks related to a lecture document or a page range of it (e.g. one chapter) |
| `outline` | `file_id` | Chapters or slide titles with page ranges (from PDF bookmarks, else slide titles; see [outline](search.md#outline)) |
| `list_modules` | `semester?` | Modules with ECTS, number of files and open exercise sheets |
| `list_files` | `module`, `semester?`, `path_contains?` | Documents of a module (newest first) with `file_id`, page count, sheet number |
| `open_assignments` | `semester?`, `include_overdue?` | [Open exercise sheets](#open-sheets) and upcoming exams; overdue sheets only with `include_overdue`, marked `overdue`. `due_source` says where a deadline comes from: `ilias`, `text` (sheet PDF) or `rhythm` (estimated) An exam's `starts_at` is a plain date (`2027-03-08`) if the semester file gives no time |

An unknown `file_id`, module or semester is an error whose message names the valid ids
(e.g. `Unknown module 'dt'. … valid module ids: la, os.`), so Claude can correct itself
instead of reading an empty result as "no material". `search_documents` also accepts part
of a module name as `module`.

### Open sheets

A sheet is **open** if it is not marked as submitted and
- its deadline is not over, or
- it has no known deadline and appeared at most `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` (default 14)
  days ago,

and its module doesn't set `track_sheets: false` (e.g. courses that only contain old
material). The status page uses the same rules. Sheets are marked as submitted from your
own ILIAS submissions ([own submissions](ilias-crawler.md#own-submissions)).

The server also sends instructions telling Claude to search first, then read the
relevant pages, and to cite sources as `<path>, p. <page>`.

Example questions:

- "Was ist auf Blatt 5 in OS zu tun?"
- "Erklär mir, wie der TLB funktioniert, mit Bezug auf die Vorlesungsfolien."
- "Welche Abgaben sind noch offen?"
- "Was kam zu Paging in den OS-Altklausuren dran?"
- "Welche Klausuraufgaben gehören zu Vorlesung 5?"

## Running it

```bash
uv run python -m athena mcp   # Streamable HTTP on ATHENA_MCP_HOST:ATHENA_MCP_PORT, path /mcp
```

- `GET /health` → `{"status": "ok"}` (no token needed).
- `POST /mcp` → MCP endpoint, requires `Authorization: Bearer <ATHENA_MCP_TOKEN>`.
- Stateless HTTP with JSON responses: no server-side sessions, so restarts and proxies
  don't break connected clients.

With `docker compose up` (see [operations.md](operations.md)) the connector runs as
`athena-mcp` on `127.0.0.1:8080`.

## Security

- Claude connects **from Anthropic's cloud**, also when you use the mobile app, so the
  connector must be reachable from the internet over HTTPS.
- Every request to `/mcp` must carry the bearer token. Without `ATHENA_MCP_TOKEN` the
  connector refuses to start unless it listens on localhost only.
- The token is compared in constant time. Use a long random value:
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store it in your
  password manager; rotate it by changing the variable and the connector settings.
- The tools only read. They cannot change data, trigger crawls or reach ILIAS.
- Recommended exposure: **Tailscale Funnel** (HTTPS with a valid certificate, no open
  router ports). Expose only the connector, nothing else.

## Testing locally with Claude Code

Before exposing anything, try it from your own machine:

```bash
export ATHENA_MCP_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
uv run python -m athena mcp &
claude mcp add --transport http athena http://localhost:8080/mcp \
  --header "Authorization: Bearer $ATHENA_MCP_TOKEN"
```

Then ask Claude Code something like "Search athena for Seitentabelle".

## Making it reachable (Tailscale Funnel)

On the machine running the connector, with Tailscale installed and Funnel allowed for
this device in the tailnet policy:

```bash
tailscale funnel --bg 8080
```

The connector is then available at `https://<machine>.<tailnet>.ts.net/mcp`. Check with
`curl https://<machine>.<tailnet>.ts.net/health`. The full server setup is in
[deployment.md](deployment.md).

Only port 8080 goes behind Funnel. The [status page](status-page.md) on port 8081 has no
authentication and stays in your tailnet (`tailscale serve`, never `tailscale funnel`).

## Adding it to Claude

In Claude (web or desktop): **Settings → Connectors → Add custom connector**:

| Field | Value |
|---|---|
| Name | `athena` |
| URL | `https://<machine>.<tailnet>.ts.net/mcp` |
| Authentication | *No sign in* |
| Request headers | `Authorization: Bearer <ATHENA_MCP_TOKEN>` |

Custom connectors are available on Pro and higher plans and are then usable in all
Claude apps, including mobile. Menu names follow Anthropic's help article
"Getting started with custom connectors using remote MCP" and may change.

## Implementation

- `src/athena/connector/server.py`: tool definitions (`build_server`), using the official
  MCP Python SDK (`mcp` 2.x, `MCPServer`).
- `src/athena/connector/app.py`: HTTP app (`create_app`) with `/health`, `/mcp` and the
  bearer-token middleware. DNS-rebinding host checks are disabled because the token
  protects the endpoint and the public hostname is not known in advance.
- Tests (`tests/unit/test_athena_connector.py`) call every tool through a real MCP
  client in-process and check the HTTP authentication.
