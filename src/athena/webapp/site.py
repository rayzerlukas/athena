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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from athena.assignments import DEFAULT_MAX_AGE_DAYS, is_finished
from athena.common.logging import get_logger
from athena.common.version import app_version
from athena.config import Settings
from athena.db.models import Item
from athena.modules import KEY_PATTERN
from athena.webapp.csrf import FIELD, Csrf, same_origin
from athena.webapp.status import Sync, load_sync

log = get_logger("athena.webapp")

HERE = Path(__file__).parent
TEMPLATES = HERE / "templates"
STATIC = HERE / "static"

DOCS = "https://github.com/rayzerlukas/athena/blob/main/docs"
"""Where the pages link to for more help."""

NAV = [
    ("/", "Overview", "overview"),
    ("/semester", "Semester", "semester"),
    ("/modules", "Modules", "modules"),
    ("/settings", "Settings", "settings"),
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
    "module_added": ("ok", "{key} added"),
    "module_removed": ("ok", "{key} deleted"),
    "module_removed_left_over": (
        "warn",
        "{key} deleted, but some of its download folders could not be removed. The log of the "
        "web process names them; delete them by hand.",
    ),
    "exams_uploaded": ("ok", "Uploaded"),
    "exam_deleted": ("ok", "Deleted"),
    "settings_saved": ("ok", "Saved"),
    "settings_unchanged": ("muted", "Nothing changed"),
    "login_saved": ("ok", "Login saved"),
}
"""Messages after a redirect (`?done=<code>&key=<module>`): fixed texts, so a link can't
put words of its own on the page."""
_KEY = re.compile(KEY_PATTERN)
MAX_FORM_BYTES = 1024 * 1024
"""Size of a posted form without files."""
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
    crawl_interval_minutes: int = 180
    """The web process's own setting; the worker's heartbeat wins (`health.worker_interval`)."""
    open_sheet_max_age_days: int = DEFAULT_MAX_AGE_DAYS
    """How long a sheet without a deadline counts as open (`athena.assignments`)."""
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

    def finished(self, item: Item, now: dt.datetime) -> bool:
        return is_finished(item, now, self.open_sheet_max_age_days)

    def now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    async def render(
        self,
        request: Request,
        template: str,
        context: dict[str, Any] | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        """The page. Its header shows the state of syncing; a page that shows it itself
        passes `sync_header` None."""
        context = context or {}
        if "sync_header" not in context:
            context["sync_header"] = await self._sync()
        nonce, new = self.csrf.nonce(request)
        values: dict[str, Any] = {
            "nav": NAV,
            "active": "",
            "version": app_version(),
            "docs": DOCS,
            "csrf_field": FIELD,
            "csrf_token": self.csrf.token(nonce),
            "message": message(request),
            "head_refresh": None,
            "refresh_url": request.url.path,
        } | context
        html = self.env.get_template(template).render(values)
        response = HTMLResponse(html, status_code=status_code, headers=SECURITY_HEADERS)
        if new:
            self.csrf.set_cookie(response, nonce)
        return response

    async def _sync(self) -> Sync | None:
        try:
            async with self.sessions() as session:
                return await load_sync(session, self.now(), self.tz)
        except (SQLAlchemyError, OSError) as e:  # the header must not break a page
            log.error("could not load the state of syncing", error=type(e).__name__)
            return None

    async def form(
        self, request: Request, max_bytes: int = MAX_FORM_BYTES, max_files: int = 0
    ) -> FormData:
        """The posted form, after the CSRF checks (`Forbidden` if they fail).

        Origin and size are checked before the body is read, so another site can't make
        this process store large files. The server enforces the declared length."""
        if not same_origin(request.headers):
            raise Forbidden
        length = request.headers.get("content-length", "")
        if not length.isascii() or not length.isdigit():
            raise HTTPException(411)
        if int(length) > max_bytes:
            raise HTTPException(413)
        form = await request.form(max_files=max_files)
        if not self.csrf.valid(request, form.get(FIELD)):
            await form.close()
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
