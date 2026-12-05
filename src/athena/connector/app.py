"""HTTP app for the MCP connector: Streamable HTTP at /mcp, bearer-token auth.

Claude connects from Anthropic's cloud, so the server must be reachable from
the internet (e.g. via Tailscale Funnel) and protected: every request to /mcp
needs `Authorization: Bearer <ATHENA_MCP_TOKEN>`. `/health` is open and only
returns {"status": "ok"}.
"""

import hmac
from zoneinfo import ZoneInfo

from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from athena.connector.server import DEFAULT_TZ, build_server

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
PUBLIC_PATHS = {"/health"}


class BearerAuth:
    """ASGI middleware: reject requests without the expected bearer token.

    Paths in PUBLIC_PATHS stay open. Lifespan events pass through untouched.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in PUBLIC_PATHS:
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                response = JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(
    sessions: async_sessionmaker[AsyncSession],
    token: str | None,
    host: str = "0.0.0.0",
    max_pages: int = 20,
    open_sheet_max_age_days: int = 14,
    tz: ZoneInfo = DEFAULT_TZ,
    crawl_interval_minutes: int = 180,
) -> ASGIApp:
    """Build the ASGI app. Without a token, only localhost binding is allowed."""
    if not token and host not in LOCAL_HOSTS:
        raise ValueError(
            "ATHENA_MCP_TOKEN is required when the connector listens on a non-local address"
        )
    server = build_server(
        sessions,
        max_pages=max_pages,
        open_sheet_max_age_days=open_sheet_max_age_days,
        tz=tz,
        crawl_interval_minutes=crawl_interval_minutes,
    )

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,  # no server-side sessions: robust behind proxies and restarts
        json_response=True,
        # Host-header checks protect unauthenticated local servers against DNS rebinding.
        # Here the bearer token protects the endpoint, and the public hostname (Funnel)
        # is not known in advance, so the check is disabled.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host=host,
    )
    return BearerAuth(app, token) if token else app
