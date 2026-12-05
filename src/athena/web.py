"""The web process (`athena web`): web app, MCP connector and health check on one port.

| Path | Serves | Auth |
|---|---|---|
| `/mcp` | MCP connector for Claude (`athena.connector`) | bearer token (`ATHENA_MCP_TOKEN`, live) |
| `/health` | `{"status": "ok"}` for health checks | none |
| everything else | the admin web app (`athena.webapp`) | none (Umbrel login in front) |

One port, so the Umbrel's `app_proxy` (one upstream per app) can serve everything:
`/` stays behind the Umbrel login, `/mcp*` is whitelisted and protected by the token.
The token check sits in front of every path starting with `/mcp` (exactly the paths
such a whitelist opens) and nowhere else; no route of the web app is under `/mcp`. The
web app has no authentication of its own, so it must never be reachable from the
internet (docs/athena/deployment.md); its forms are protected against CSRF.
"""

from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from athena.connector.app import MCP_PATH, BearerAuth, TokenProvider, create_mcp_app
from athena.connector.server import DEFAULT_TZ
from athena.webapp import create_site

TOKEN_REQUIRED = (
    "ATHENA_MCP_TOKEN is required: athena web does not start without it, also on localhost, "
    "because a proxy on the same machine (Tailscale Funnel, Umbrel app_proxy) would make /mcp "
    'public. Generate one with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
)


def is_connector_path(path: str) -> bool:
    """Paths routed to the connector (token required): `/mcp`, `/mcp/…` and `/mcp…`."""
    return path.startswith(MCP_PATH)


class WebApp:
    """ASGI app dispatching by path; lifespan events go to the connector.

    The connector's lifespan runs the MCP session manager; the web app has none.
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
    token: str | TokenProvider | None,
    max_pages: int = 20,
    open_sheet_max_age_days: int = 14,
    tz: ZoneInfo = DEFAULT_TZ,
    crawl_interval_minutes: int = 180,
) -> WebApp:
    """Build the ASGI app. The token is always required, whatever the listen address:
    a proxy on the same machine (Tailscale Funnel, app_proxy) connects from localhost.

    `token` may be a function returning the current token (`live_config.current_token`):
    it is asked on every `/mcp` request, so a rotated token applies without a restart.
    """
    if not token or (callable(token) and not token()):
        raise ValueError(TOKEN_REQUIRED)
    connector = BearerAuth(
        create_mcp_app(
            sessions,
            max_pages=max_pages,
            open_sheet_max_age_days=open_sheet_max_age_days,
            tz=tz,
            crawl_interval_minutes=crawl_interval_minutes,
        ),
        token,
    )
    site = create_site(
        sessions,
        data_dir,
        tz,
        max_age_days=open_sheet_max_age_days,
        crawl_interval_minutes=crawl_interval_minutes,
    )
    return WebApp(connector, site)
