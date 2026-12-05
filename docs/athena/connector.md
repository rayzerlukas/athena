# MCP connector

The connector makes athena a source for Claude: in any Claude chat (web, desktop,
mobile) Claude can search and read your course material and look up open assignments.
It runs on your **Claude subscription**; no API key or per-token costs are involved.

## Tools

All tools are read-only (`readOnlyHint`).

| Tool | Arguments | Returns |
|---|---|---|
| `search_documents` | `query`, `module?`, `limit?` (1-50, default 10), `include_submissions?` (own uploads, default no) | Ranked page hits: `file_id`, `path`, `page`, `page_count`, `module`, `snippet`, `other_pages` (further matching pages of the same file), `chapter` (outline entry of the page; empty without PDF bookmarks); see [ranking](search.md#ranking) |
| `read_document` | `file_id`, `first_page?` (default 1), `last_page?` | Page texts, at most `ATHENA_MCP_MAX_PAGES` per call, plus a `note` telling Claude how to continue, or why there is no text (not extracted yet, extraction failed, or a file type athena does not extract, such as images, archives or slides in `.pptx`) |
| `outline` | `file_id` | Chapters with page ranges, from the PDF's bookmarks (see [outline](search.md#outline)); without entries a `note` says why: no bookmarks, not a PDF (outlines exist only for PDFs with bookmarks), or no text (as for `read_document`) |
| `list_modules` | – | `modules`: modules with their ILIAS course refs, number of files and open exercise sheets; `crawl`: [crawl health](#crawl-health) |
| `list_files` | `module`, `path_contains?` | Documents of a module (newest first) with `file_id`, page count, sheet number, `downloaded_at` |
| `open_assignments` | `include_overdue?` | `assignments`: [open exercise sheets](#open-sheets); overdue sheets only with `include_overdue`, marked `overdue`. A sheet's `due_at` is its ILIAS deadline, `null` if unknown. `crawl`: [crawl health](#crawl-health) |

An unknown `file_id` or module is an error whose message names the valid ids
(e.g. `Unknown module 'dt'. … valid module ids: la, os.`), so Claude can correct itself
instead of reading an empty result as "no material". `search_documents` also accepts part
of a module name as `module`.

athena knows no semesters, exam dates or lecture schedules ([decisions.md](../decisions.md#modules-only-managed-in-the-database)):
the modules are the current ones, managed with `athena modules`
([operations.md](operations.md#modules)).

All times (`due_at`, `downloaded_at`, `last_success_at`) are in local time (`ATHENA_TIMEZONE`)
with their UTC offset, e.g. `2026-12-09T12:00:00+01:00`. Found in real use: with UTC times
(`…T09:00:00Z`) Claude told the user "09:00 (UTC)" for a 10:00 exam.

### Open sheets

A sheet is **open** if it is not marked as submitted and
- it has an [ILIAS deadline](ilias-crawler.md#sheet-deadlines) that is not over (overdue
  sheets only with `include_overdue`), or
- it has no deadline ("deadline unknown", `due_at: null`) and appeared at most
  `ATHENA_OPEN_SHEET_MAX_AGE_DAYS` (default 14) days ago (by the date athena first saw it;
  nothing is read from the sheet).

The web app uses the same rules. Sheets are marked as submitted from your
own ILIAS submissions ([own submissions](ilias-crawler.md#own-submissions)) or by hand in
the web app ([sheets](web-app.md#sheets); an ILIAS submission wins).

### Crawl health

athena sends no notifications; Claude is the only interface, so Claude has to notice when
athena's data is outdated. `open_assignments` and `list_modules` therefore return a
`crawl` object next to their results:

| Field | Meaning |
|---|---|
| `last_success_at` | End of the last successful crawl (local time), `null` if none succeeded yet |
| `last_error` | Why the data is not refreshed, `null` if nothing is wrong: `worker not running, nothing is being crawled`, `ILIAS download failed (…)` (e.g. login failed), or `crawl failed with an internal error (<exception class>)` |
| `stale` | `true` if the last successful crawl is older than 2 × `ATHENA_CRAWL_INTERVAL_MINUTES` (3 × while a crawl is running) or there is none, the last crawl failed, or the worker is not running |
| `enabled` | `false` if crawling is disabled (`ATHENA_CRAWL_INTERVAL_MINUTES=0`) |

The server's instructions tell Claude to mention it when `stale` is true ("athena's data
is from …, the last crawl failed: …"). The source is the worker's `crawl` events and its
heartbeat, the same as for the [web app](web-app.md); nothing extra is stored.
The worker counts as not running when its heartbeat is older than 5 minutes; this
takes precedence over the result of the last crawl, since it explains why nothing changes.
The interval is the one the worker uses now (from its heartbeat; it can be changed live,
[configuration.md](configuration.md#live-settings)); `ATHENA_CRAWL_INTERVAL_MINUTES` of the
web process is only the fallback.
The interval is the wait after a crawl finishes, so a long crawl delays the next success:
while the worker is crawling, a last success within 3 × the interval still counts as fresh.
Without ILIAS credentials or modules, crawls only index the local files and count as
successful, so the data never turns stale.
With crawling disabled the data is deliberately not refreshed, so it is never `stale`
and `last_error` stays `null`. `last_error` holds at most the exception's class name,
never its message, so it cannot leak credentials or URLs.

The server also sends instructions telling Claude to search first, then read the
relevant pages, to cite sources as `<path>, p. <page>`, and to mention stale data.

Example questions:

- "Was ist auf Blatt 5 in OS zu tun?"
- "Erklär mir, wie der TLB funktioniert, mit Bezug auf die Vorlesungsfolien."
- "Welche Abgaben sind noch offen?"
- "Was kam zu Paging in den OS-Altklausuren dran?"

## Running it

The connector is part of the web process, next to the [web app](web-app.md):

```bash
uv run python -m athena web   # on ATHENA_WEB_HOST:ATHENA_WEB_PORT (127.0.0.1:8080);
                              # /mcp needs ATHENA_MCP_TOKEN, also locally
```

- `POST /mcp` → MCP endpoint (Streamable HTTP), requires
  `Authorization: Bearer <ATHENA_MCP_TOKEN>`. `/mcp/` is answered like `/mcp`, without a
  redirect (a redirect behind a proxy could drop the header). Every path starting with
  `/mcp` needs the token; no other path does.
- `GET /health` → `{"status": "ok"}` (no token needed).
- `/` → the web app (no token, no authentication: never public).
- Stateless HTTP with JSON responses: no server-side sessions, so restarts and proxies
  don't break connected clients.

With `docker compose up` (see [operations.md](operations.md)) it runs as `athena-web` on
`127.0.0.1:8080`.

## Security

- Claude connects **from Anthropic's cloud**, also when you use the mobile app, so the
  connector must be reachable from the internet over HTTPS.
- Every request to `/mcp` must carry the bearer token (`Authorization: Bearer <token>`;
  the scheme is case-insensitive). The token must have **at least 32 characters**
  (`live_config.MIN_TOKEN_LENGTH`). **`/mcp` is never unauthenticated:** without
  `ATHENA_MCP_TOKEN` (first start), or with one that is blank or shorter than 32
  characters (set by hand), `athena web` still starts, so the web app can generate a
  token, but it refuses every `/mcp*` request with 401, with or without a header, and
  logs a warning at start. The web app's page "Connector" then says "Token zu kurz,
  bitte neu erzeugen". A local address protects nothing: Tailscale Funnel and the
  Umbrel's `app_proxy` connect from the same machine.
- Generate the token in the web app (page "Connector", [web-app.md](web-app.md#connector)):
  43 random characters, shown once, then only "gesetzt" with its last four characters.
  Or by hand: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store it in
  your password manager. Rotate it on the same page (with a confirmation) and then in
  Claude's connector settings. The token is compared in constant time. A token in the env
  file (`ATHENA_ENV_FILE`) is read live: a new one applies to the next request without a
  restart, and the old one stops working at once
  ([configuration.md](configuration.md#live-settings)).
- The tools only read. They cannot change data, trigger crawls or reach ILIAS.
- Recommended exposure: **Tailscale Funnel** (HTTPS with a valid certificate, no open
  router ports) for the path `/mcp` only. The web app on the same port has no
  authentication and must not be funneled ([deployment.md](deployment.md#tailscale)).

## Testing locally with Claude Code

Before exposing anything, try it from your own machine:

```bash
export ATHENA_MCP_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
uv run python -m athena web &
claude mcp add --transport http athena http://localhost:8080/mcp \
  --header "Authorization: Bearer $ATHENA_MCP_TOKEN"
```

Then ask Claude Code something like "Search athena for Seitentabelle".

## Making it reachable (Tailscale Funnel)

On the machine running the connector, with Tailscale installed and Funnel allowed for
this device in the tailnet policy:

```bash
tailscale funnel --bg --set-path /mcp http://127.0.0.1:8080/mcp
```

The connector is then available at `https://<machine>.<tailnet>.ts.net/mcp`. Check with
`curl -i https://<machine>.<tailnet>.ts.net/mcp` (401 without the token).

Funnel only `/mcp`, never the whole port (`tailscale funnel 8080`): the
[web app](web-app.md) at `/` has no authentication. How to reach the web app
in your tailnet at the same time, and what to avoid, is in
[deployment.md](deployment.md#tailscale).

## Adding it to Claude

The web app's page "Connector" shows the URL (derived from the address you opened it
with, if that is a `ts.net` name) and these steps. In Claude (web or desktop):
**Settings → Connectors → Add custom connector**:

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
- `src/athena/connector/app.py`: the MCP HTTP app at `/mcp` (`create_mcp_app`) and the
  bearer-token middleware. DNS-rebinding host checks are disabled because the token
  protects the endpoint and the public hostname is not known in advance.
- `src/athena/web.py`: the web process; routes `/mcp…` through the token check to the
  MCP app (whose lifespan runs the MCP session manager) and everything else to the status
  page.
- Tests: `tests/unit/test_athena_connector.py` calls every tool through a real MCP client
  in-process; `tests/unit/test_athena_web.py` checks the routing and the authentication.
