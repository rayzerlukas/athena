"""HTTP app for the MCP connector: Streamable HTTP at /mcp, bearer-token auth.

Claude connects from Anthropic's cloud, so the connector must be reachable from
the internet (e.g. via Tailscale Funnel) and protected: every request to /mcp
needs `Authorization: Bearer <ATHENA_MCP_TOKEN>`. The app is mounted at /mcp in
the web process (`athena.web`), which puts `BearerAuth` in front of it.
"""

import hmac
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from athena.assignments import DEFAULT_MAX_AGE_DAYS
from athena.connector.server import DEFAULT_DATA_DIR, DEFAULT_TZ, build_server
from athena.live_config import usable_token

MCP_PATH = "/mcp"

TokenProvider = Callable[[], str | None]
"""Returns the expected token now (e.g. `live_config.current_token`); None, empty or
shorter than `live_config.MIN_TOKEN_LENGTH` rejects every request."""


class BearerAuth:
    """ASGI middleware: reject HTTP requests without the expected bearer token.

    `token` is a fixed token or a function returning the current one, asked on every
    request, so a rotated token applies without a restart. Lifespan events pass through
    untouched.
    """

    def __init__(self, app: ASGIApp, token: str | TokenProvider) -> None:
        if not token:
            raise ValueError("BearerAuth needs a non-empty token")
        self.app = app
        self.token: TokenProvider = token if callable(token) else lambda: token

    def authorized(self, header: bytes) -> bool:
        """`Bearer <token>`; the scheme is case-insensitive (RFC 7235)."""
        # no token (first start) or one shorter than MIN_TOKEN_LENGTH: nothing gets in
        expected = usable_token(self.token())
        if expected is None:
            return False
        scheme, _, given = header.strip().partition(b" ")
        if scheme.lower() != b"bearer":
            return False
        return hmac.compare_digest(given.strip(), expected.encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        header = dict(scope.get("headers", [])).get(b"authorization", b"")
        if scope["type"] == "http" and not self.authorized(header):
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_mcp_app(
    sessions: async_sessionmaker[AsyncSession],
    max_pages: int = 20,
    tz: ZoneInfo = DEFAULT_TZ,
    crawl_interval_minutes: int = 180,
    open_sheet_max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> Starlette:
    """The MCP endpoint at `MCP_PATH`, without authentication.

    Its lifespan runs the MCP session manager: whoever mounts it must forward
    lifespan events to it.
    """
    server = build_server(
        sessions,
        max_pages=max_pages,
        tz=tz,
        crawl_interval_minutes=crawl_interval_minutes,
        open_sheet_max_age_days=open_sheet_max_age_days,
        data_dir=data_dir,
    )
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,  # no server-side sessions: robust behind proxies and restarts
        json_response=True,
        # Host-header checks protect unauthenticated local servers against DNS rebinding.
        # Here the bearer token protects the endpoint, and the public hostname (Funnel)
        # is not known in advance, so the check is disabled.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
