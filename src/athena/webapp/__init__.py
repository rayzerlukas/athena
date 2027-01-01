"""The admin web app at `/`, served by `athena web` next to the connector.

Server-rendered (Starlette + Jinja2 templates in `templates/`, plain CSS and one small
script in `static/`, no build step). English texts.

| Path | Page |
|---|---|
| `GET /` | overview: open sheets and progress per module, last sync, problems, setup steps |
| `POST /crawl` | queue a `crawl` job (`athena.jobs`) |
| `GET /jobs/<id>` | the job line alone, polled by the page while a job runs |
| `GET /semester` | every sheet by week and module (`/sheets` redirects here) |
| `GET /modules`, `GET /modules/new`, `POST /modules` | list and add modules |
| `GET/POST /modules/<key>/delete` | confirmation, then delete |
| `GET/POST /modules/<key>/exams` | past exams the user uploaded: list, upload |
| `GET/POST /modules/<key>/exams/<id>/delete` | confirmation, then delete |
| `GET /ilias`, `POST /ilias` | ILIAS login: username, password, TOTP secret (`live_config.save`) |
| `POST /ilias/test` | queue a `test_login` job; the page polls it like the overview |
| `GET /connector` | connector token state, URL, how to add it in Claude |
| `GET /connector/rotate` | confirmation before replacing the token |
| `POST /connector/token` | generate (or, confirmed, rotate) the token; shown once, in this answer |
| `GET /settings`, `POST /settings` | interval and videos (`live_config.save`), process states |
| `GET /unreadable` | documents without text or with an extraction error |
| `GET /files/<id>` | a document from the index (PDF inline) |
| `GET /health` | `{"status": "ok"}` |

No authentication of its own: it relies on the Umbrel login (or the tailnet) and must
never be reachable from the internet. Every write is a POST form with CSRF protection
(`athena.webapp.csrf`), answered with 303 (post/redirect/get), 400 for invalid input,
403 when the CSRF check fails; every change is logged in `events` with source `web`.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from athena.assignments import DEFAULT_MAX_AGE_DAYS
from athena.config import Settings
from athena.webapp import (
    connector,
    dashboard,
    documents,
    ilias,
    modules,
    semester,
    settings,
    uploads,
)
from athena.webapp.csrf import Csrf
from athena.webapp.site import STATIC, Forbidden, Site

Handler = Callable[[Site, Request], Awaitable[Response]]


def _bind(site: Site, handler: Handler) -> Callable[[Request], Awaitable[Response]]:
    async def endpoint(request: Request) -> Response:
        return await handler(site, request)

    endpoint.__name__ = handler.__name__
    return endpoint


async def _health(_: Request) -> Response:
    return JSONResponse({"status": "ok"})


async def _old_sheets(_: Request) -> Response:
    return RedirectResponse("/semester", status_code=301)


def create_site(
    sessions: async_sessionmaker[AsyncSession],
    data_dir: Path,
    tz: ZoneInfo,
    crawl_interval_minutes: int = 180,
    open_sheet_max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    load_settings: Callable[[], Settings] = Settings.load,
    csrf: Csrf | None = None,
) -> Starlette:
    """The ASGI app of the web app (everything but `/mcp`, see `athena.web`)."""
    site = Site(
        sessions,
        data_dir,
        tz,
        crawl_interval_minutes=crawl_interval_minutes,
        open_sheet_max_age_days=open_sheet_max_age_days,
        load_settings=load_settings,
        csrf=csrf or Csrf(),
    )

    def route(path: str, handler: Handler, methods: list[str] | None = None) -> Route:
        return Route(path, _bind(site, handler), methods=methods or ["GET"])

    async def forbidden(request: Request, _: Exception) -> Response:
        return await site.render(request, "error.html", {"status": 403}, status_code=403)

    async def http_error(request: Request, exc: Exception) -> Response:
        status = exc.status_code if isinstance(exc, HTTPException) else 500
        return await site.render(request, "error.html", {"status": status}, status_code=status)

    return Starlette(
        routes=[
            route("/", dashboard.dashboard),
            route("/crawl", dashboard.crawl_now, ["POST"]),
            route("/sync", dashboard.sync_fragment),
            route("/jobs/{job_id:int}", dashboard.job_fragment),
            route("/files/{file_id:int}", dashboard.document),
            route("/modules", modules.modules_page),
            route("/modules", modules.add, ["POST"]),
            route("/modules/new", modules.form_page),
            route("/modules/{key}/delete", modules.confirm_delete),
            route("/modules/{key}/delete", modules.delete, ["POST"]),
            route("/modules/{key}/exams", uploads.exams_page),
            route("/modules/{key}/exams", uploads.upload, ["POST"]),
            route("/modules/{key}/exams/{file_id:int}/delete", uploads.confirm_delete),
            route("/modules/{key}/exams/{file_id:int}/delete", uploads.delete, ["POST"]),
            route("/semester", semester.semester_page),
            Route("/sheets", _old_sheets),
            route("/unreadable", documents.unreadable_page),
            route("/ilias", ilias.ilias_page),
            route("/ilias", ilias.save, ["POST"]),
            route("/ilias/test", ilias.request_login_test, ["POST"]),
            route("/connector", connector.connector_page),
            route("/connector/rotate", connector.confirm_rotate),
            route("/connector/token", connector.generate, ["POST"]),
            route("/settings", settings.settings_page),
            route("/settings", settings.save, ["POST"]),
            Route("/health", _health),
            Mount("/static", StaticFiles(directory=STATIC), name="static"),
        ],
        exception_handlers={Forbidden: forbidden, HTTPException: http_error},
    )
