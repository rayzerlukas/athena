"""Connector (`/connector`): generate or rotate the bearer token `ATHENA_MCP_TOKEN`
(written with `live_config.save`), the connector URL and how to add it in Claude.

The new token is shown **once**, in the answer to the POST that generated it (no
post/redirect/get: a redirect would need the token in the URL or stored for later).
Every other page only says "gesetzt" and the token's last four characters. The web
process reads the token live (`live_config.current_token`), so the new one applies to
the next `/mcp` request and the old one stops working at once; replacing an existing
token therefore needs a confirmation (`/connector/rotate`).
"""

import re
import secrets

from starlette.requests import Request
from starlette.responses import Response

from athena import env_file, live_config
from athena.common.logging import get_logger
from athena.connector.app import MCP_PATH
from athena.env_file import EnvFileError
from athena.live_config import TOKEN_KEY, ConfigError
from athena.webapp.settings import current
from athena.webapp.site import Site, redirect

log = get_logger("athena.webapp")

TOKEN_BYTES = 32
"""`secrets.token_urlsafe(32)`: 43 characters, above `live_config.MIN_TOKEN_LENGTH`."""
PLACEHOLDER_URL = f"https://<dein-gerät>.<tailnet>.ts.net{MCP_PATH}"
_TS_NET = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+ts\.net")
CONFIRM = "rotate"


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def connector_url(request: Request) -> tuple[str, bool]:
    """The public connector URL if the page was opened through a Tailscale name
    (`<machine>.<tailnet>.ts.net`, any port: Funnel serves `/mcp` on 443), else a
    placeholder; `True` if it was derived from the request."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    name = host.split(",")[0].strip().lower().rsplit(":", 1)[0]
    if _TS_NET.fullmatch(name):
        return f"https://{name}{MCP_PATH}", True
    return PLACEHOLDER_URL, False


def _state(site: Site) -> tuple[str | None, str | None]:
    """The current token (never rendered) and an error if the settings can't be read."""
    settings, error = current(site)
    token = settings.mcp_token.get_secret_value() if settings and settings.mcp_token else None
    return token or None, error


async def page(
    site: Site,
    request: Request,
    *,
    created: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    token, load_error = _state(site)
    url, derived = connector_url(request)
    return site.render(
        request,
        "connector.html",
        {
            "active": "connector",
            "token_set": token is not None,
            "token_tail": token[-4:] if token and not created else "",
            "created": created,
            "fixed": TOKEN_KEY in live_config.overridden(),
            "env_file": env_file.path(),
            "error": error or load_error,
            "url": url,
            "url_derived": derived,
        },
        status_code=400 if error and status_code == 200 else status_code,
    )


async def connector_page(site: Site, request: Request) -> Response:
    return await page(site, request)


async def confirm_rotate(site: Site, request: Request) -> Response:
    token, error = _state(site)
    if token is None or error:
        return redirect("/connector")
    return site.render(
        request,
        "connector_rotate.html",
        {"active": "connector", "token_tail": token[-4:], "confirm": CONFIRM},
    )


async def generate(site: Site, request: Request) -> Response:
    """Generate a token (first one) or replace the current one (with `confirm=rotate`
    from the confirmation page) and show it once, in this response."""
    data = await site.form(request)
    token, load_error = _state(site)
    if load_error:
        return await page(site, request, error=load_error)
    if token is not None and data.get("confirm") != CONFIRM:
        return await page(
            site,
            request,
            error="Nicht bestätigt: Ein vorhandener Token wird nur über „Token erneuern“ "
            "ersetzt, weil der alte dann sofort ungültig ist.",
        )
    created = new_token()
    async with site.sessions() as session:
        try:
            await live_config.save(session, {TOKEN_KEY: created})
        except EnvFileError as e:
            log.error("could not write the env file", error=str(e))
            return await page(
                site,
                request,
                error="Konnte nicht speichern: es gibt keine Einstellungsdatei (ATHENA_ENV_FILE) "
                "oder sie lässt sich nicht schreiben.",
            )
        except ConfigError as e:
            return await page(site, request, error=f"Konnte nicht speichern: {e}")
    log.info("connector token generated", rotated=token is not None)
    return await page(site, request, created=created)
