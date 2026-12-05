"""What every page of the web app shares: templates, CSRF, messages, security headers."""

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from athena.common.version import app_version
from athena.config import Settings
from athena.modules import KEY_PATTERN
from athena.webapp.csrf import FIELD, Csrf

HERE = Path(__file__).parent
TEMPLATES = HERE / "templates"
STATIC = HERE / "static"

NAV = [
    ("/", "Übersicht", "dashboard"),
    ("/modules", "Module", "modules"),
    ("/sheets", "Blätter", "sheets"),
    ("/ilias", "ILIAS-Login", "ilias"),
    ("/connector", "Connector", "connector"),
    ("/settings", "Einstellungen", "settings"),
]

SECURITY_HEADERS = {
    # no inline scripts or styles: everything comes from /static
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "form-action 'self'; frame-ancestors 'self'; base-uri 'none'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}

MESSAGES = {
    "crawl_requested": ("ok", "Crawl angefordert. Der Worker beginnt in wenigen Sekunden."),
    "module_added": ("ok", "Modul {key} angelegt. Der nächste Crawl lädt es herunter."),
    "module_removed": ("ok", "Modul {key} gelöscht."),
    "module_removed_left_over": (
        "warn",
        "Modul {key} gelöscht, aber nicht alle heruntergeladenen Ordner konnten gelöscht "
        "werden. Das Protokoll des Web-Prozesses nennt sie; bitte von Hand löschen.",
    ),
    "settings_saved": (
        "ok",
        "Gespeichert. Der Worker übernimmt die Einstellungen vor dem nächsten Crawl.",
    ),
    "settings_unchanged": ("muted", "Nichts geändert."),
    "login_saved": (
        "ok",
        "ILIAS-Login gespeichert. Mit „Login testen“ prüfen, ob die Anmeldung klappt.",
    ),
    "login_test_requested": ("ok", "Login-Test angefordert."),
}
"""Messages after a redirect (`?done=<code>&key=<module>`): fixed texts, so a link can't
put words of its own on the page."""
_KEY = re.compile(KEY_PATTERN)
MAX_ID = 2**31 - 1
"""Largest id in a path: files and items have 32-bit ids, and a larger number would make
the database driver fail (500) instead of finding nothing."""


class Forbidden(Exception):
    """A POST that failed the CSRF checks (403)."""


@dataclass
class Site:
    sessions: async_sessionmaker[AsyncSession]
    data_dir: Path
    tz: ZoneInfo
    max_age_days: int = 14
    crawl_interval_minutes: int = 180
    """The web process's own setting; the worker's heartbeat wins (`health.worker_interval`)."""
    load_settings: Callable[[], Settings] = Settings.load
    """Current settings, read again on each request (the settings page)."""
    csrf: Csrf = field(default_factory=Csrf)
    env: Environment = field(
        default_factory=lambda: Environment(
            loader=FileSystemLoader(TEMPLATES),
            autoescape=True,
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
    )

    def now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    def render(
        self,
        request: Request,
        template: str,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        nonce, new = self.csrf.nonce(request)
        values: dict[str, Any] = {
            "nav": NAV,
            "active": "",
            "version": app_version(),
            "csrf_field": FIELD,
            "csrf_token": self.csrf.token(nonce),
            "message": message(request),
            "head_refresh": None,
            "refresh_url": request.url.path,
        } | (context or {})
        html = self.env.get_template(template).render(values)
        response = HTMLResponse(html, status_code=status_code, headers=SECURITY_HEADERS)
        if new:
            self.csrf.set_cookie(response, nonce)
        return response

    async def form(self, request: Request) -> FormData:
        """The posted form, after the CSRF checks (`Forbidden` if they fail)."""
        form = await request.form()
        if not self.csrf.valid(request, form.get(FIELD)):
            raise Forbidden
        return form


def message(request: Request) -> tuple[str, str] | None:
    """The message named by `?done=…` (see `MESSAGES`), or None."""
    found = MESSAGES.get(request.query_params.get("done", ""))
    if found is None:
        return None
    kind, text = found
    key = request.query_params.get("key", "")
    return kind, text.format(key=key if _KEY.fullmatch(key) else "")


def redirect(path: str, **params: str) -> RedirectResponse:
    """303 See Other after a POST (post/redirect/get)."""
    query = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(path + query, status_code=303)


def not_found() -> HTTPException:
    return HTTPException(404)


def path_id(request: Request, name: str) -> int | None:
    """The `{name:int}` path parameter, or None if it is too large to be an id."""
    value: int = request.path_params[name]
    return value if value <= MAX_ID else None
