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
internet (docs/setup.md); its forms are protected against CSRF.

The process starts without a token (first start: the web app generates one). Until
one of at least `live_config.MIN_TOKEN_LENGTH` characters is set, `/mcp*` answers every
request with 401, so `/mcp` is never unauthenticated.
"""

from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from athena.assignments import DEFAULT_MAX_AGE_DAYS
from athena.connector.app import MCP_PATH, BearerAuth, TokenProvider, create_mcp_app
from athena.connector.server import DEFAULT_TZ
from athena.live_config import MIN_TOKEN_LENGTH, usable_token
from athena.webapp import create_site

NO_TOKEN = (
    "no connector token (ATHENA_MCP_TOKEN) is set: /mcp refuses every request until one is "
    "generated in the web app (Settings → Claude) or set in the configuration"
)
TOKEN_TOO_SHORT = (
    f"the connector token (ATHENA_MCP_TOKEN) is shorter than {MIN_TOKEN_LENGTH} characters: "
    "/mcp refuses every request until a new one is generated in the web app (Settings → Claude)"
)


def token_warning(token: str | None) -> str | None:
    """What `athena web` warns about at start: no token, or one too short to be used."""
    if usable_token(token):
        return None
    return TOKEN_TOO_SHORT if (token or "").strip() else NO_TOKEN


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
    token: str | TokenProvider | None = None,
    max_pages: int = 20,
    tz: ZoneInfo = DEFAULT_TZ,
    crawl_interval_minutes: int = 180,
    open_sheet_max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> WebApp:
    """Build the ASGI app. Every `/mcp*` request needs the token, whatever the listen
    address: a proxy on the same machine (Tailscale Funnel, app_proxy) connects from
    localhost.

    `token` may be a function returning the current token (`live_config.current_token`):
    it is asked on every `/mcp` request, so a rotated token applies without a restart.
    Without a token (None, empty, or a function returning neither) every `/mcp*` request
    is refused until one is set.
    """
    provider: TokenProvider = token if callable(token) else (lambda: token or None)
    connector = BearerAuth(
        create_mcp_app(
            sessions,
            max_pages=max_pages,
            tz=tz,
            crawl_interval_minutes=crawl_interval_minutes,
            open_sheet_max_age_days=open_sheet_max_age_days,
            data_dir=data_dir,
        ),
        provider,
    )
    site = create_site(
        sessions,
        data_dir,
        tz,
        crawl_interval_minutes=crawl_interval_minutes,
        open_sheet_max_age_days=open_sheet_max_age_days,
    )
    return WebApp(connector, site)
