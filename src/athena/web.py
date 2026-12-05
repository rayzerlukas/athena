"""The web process (`athena web`): status page, MCP connector and health check on one port.

| Path | Serves | Auth |
|---|---|---|
| `/mcp` | MCP connector for Claude (`athena.connector`) | bearer token (`ATHENA_MCP_TOKEN`) |
| `/health` | `{"status": "ok"}` for health checks | none |
| everything else | status page (`athena.status_page`), later the web app | none |

One port, so the Umbrel's `app_proxy` (one upstream per app) can serve everything:
`/` stays behind the Umbrel login, `/mcp*` is whitelisted and protected by the token.
The token check sits in front of every path starting with `/mcp` (exactly the paths
such a whitelist opens) and nowhere else. The status page has no authentication, so
it must never be reachable from the internet (docs/athena/deployment.md).
"""

from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from athena.connector.app import MCP_PATH, BearerAuth, create_mcp_app
from athena.connector.server import DEFAULT_TZ
from athena.status_page import create_status_app

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_connector_path(path: str) -> bool:
    """Paths routed to the connector (token required): `/mcp`, `/mcp/…` and `/mcp…`."""
    return path.startswith(MCP_PATH)


class WebApp:
    """ASGI app dispatching by path; lifespan events go to the connector.

    The connector's lifespan runs the MCP session manager; the status page has none.
    `/mcp/` is served like `/mcp` instead of redirecting: a redirect to an absolute URL
    built behind a proxy can change scheme or host, and clients drop the Authorization
    header on such a redirect.
    """

    def __init__(self, connector: ASGIApp, site: ASGIApp) -> None:
        self.connector = connector
        self.site = site

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.connector(scope, receive, send)
            return
        path = scope.get("path", "")
        if not is_connector_path(path):
            await self.site(scope, receive, send)
            return
        if path == MCP_PATH + "/":
            scope = {**scope, "path": MCP_PATH, "raw_path": MCP_PATH.encode()}
        await self.connector(scope, receive, send)


def create_web_app(
    sessions: async_sessionmaker[AsyncSession],
    data_dir: Path,
    token: str | None,
    host: str = "127.0.0.1",
    max_pages: int = 20,
    open_sheet_max_age_days: int = 14,
    tz: ZoneInfo = DEFAULT_TZ,
) -> WebApp:
    """Build the ASGI app. Without a token, only localhost binding is allowed."""
    if not token and host not in LOCAL_HOSTS:
        raise ValueError(
            "ATHENA_MCP_TOKEN is required when the web process listens on a non-local address"
        )
    connector: ASGIApp = create_mcp_app(
        sessions, max_pages=max_pages, open_sheet_max_age_days=open_sheet_max_age_days, tz=tz
    )
    if token:
        connector = BearerAuth(connector, token)
    site = create_status_app(sessions, data_dir, tz, max_age_days=open_sheet_max_age_days)
    return WebApp(connector, site)
