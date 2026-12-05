"""Connector (`/connector`): generate or rotate the bearer token `ATHENA_MCP_TOKEN`
(written with `live_config.save`), the connector URL and how to add it in Claude.

The new token is shown **once**, in the answer to the POST that generated it (no
post/redirect/get: a redirect would need the token in the URL or stored for later).
Every other page only says "gesetzt" and the token's last four characters. The web
process reads the token live (`live_config.current_token`), so the new one applies to
the next `/mcp` request and the old one stops working at once; replacing an existing
token therefore needs a confirmation (`/connector/rotate`), bound to the token it
replaces. A token shorter than `live_config.MIN_TOKEN_LENGTH` (set by hand) counts as
none: `/mcp` refuses it and the page asks for a new one.
"""

import hmac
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


class State:
    """The token as the page sees it; its value is never rendered."""

    def __init__(self, site: Site) -> None:
        settings, self.error = current(site)
        secret = settings.mcp_token if settings else None
        raw = secret.get_secret_value() if secret else ""
        self.token = live_config.usable_token(raw)
        """The token `/mcp` accepts, or None."""
        self.too_short = self.token is None and bool(raw.strip())
        """A token is set (by hand) but shorter than `MIN_TOKEN_LENGTH`: `/mcp` refuses it."""


def confirmation(site: Site, token: str) -> str:
    """The `confirm` value of the rotation form: bound to the token it replaces (an HMAC
    with the process's secret), so re-sending the form after the rotation (reload of the
    page showing the new token) is refused instead of rotating again."""
    return site.csrf.token(f"rotate:{token}")


async def page(
    site: Site,
    request: Request,
    *,
    created: str | None = None,
    error: str | None = None,
) -> Response:
    state = State(site)
    url, derived = connector_url(request)
    return site.render(
        request,
        "connector.html",
        {
            "active": "connector",
            "token_set": state.token is not None,
            "token_tail": state.token[-4:] if state.token and not created else "",
            "too_short": state.too_short,
            "min_length": live_config.MIN_TOKEN_LENGTH,
            "created": created,
            "fixed": TOKEN_KEY in live_config.overridden(),
            "env_file": env_file.path(),
            "error": error or state.error,
            "url": url,
            "url_derived": derived,
        },
        status_code=400 if error else 200,
    )


async def connector_page(site: Site, request: Request) -> Response:
    return await page(site, request)


async def confirm_rotate(site: Site, request: Request) -> Response:
    state = State(site)
    if state.token is None or state.error:
        return redirect("/connector")
    return site.render(
        request,
        "connector_rotate.html",
        {
            "active": "connector",
            "token_tail": state.token[-4:],
            "confirm": confirmation(site, state.token),
        },
    )


NOT_CONFIRMED = (
    "Nicht bestätigt: Ein vorhandener Token wird nur über „Token erneuern“ ersetzt, weil der "
    "alte dann sofort ungültig ist. Wurde die Seite mit dem neuen Token neu geladen, gilt "
    "weiterhin der dort angezeigte Token."
)


async def generate(site: Site, request: Request) -> Response:
    """Generate a token (none usable yet) or replace the current one (with the `confirm`
    value of the confirmation page for exactly that token) and show it once, here."""
    data = await site.form(request)
    state = State(site)
    if state.error:
        return await page(site, request, error=state.error)
    if state.token is not None:
        given = data.get("confirm")
        expected = confirmation(site, state.token)
        if not isinstance(given, str) or not hmac.compare_digest(given, expected):
            return await page(site, request, error=NOT_CONFIRMED)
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
    log.info("connector token generated", rotated=state.token is not None)
    return await page(site, request, created=created)
