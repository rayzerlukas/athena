"""The admin web app at `/` (#42, #88, #89), served by `athena web` next to the connector.

Server-rendered (Starlette + Jinja2 templates in `templates/`, plain CSS and one small
script in `static/`, no build step). German texts.

| Path | Page |
|---|---|
| `GET /` | dashboard: setup checklist, problems, last crawl, "Jetzt crawlen", sheets, … |
| `POST /crawl` | queue a `crawl` job (`athena.jobs`) |
| `GET /jobs/<id>` | the job box alone, polled by the dashboard while a job runs |
| `GET /modules`, `POST /modules` | list and add modules |
| `GET/POST /modules/<key>/delete` | confirmation, then delete |
| `GET /sheets`, `POST /sheets/<id>` | sheets; mark as submitted or not |
| `GET /ilias`, `POST /ilias` | ILIAS login: username, password, TOTP secret (`live_config.save`) |
| `POST /ilias/test` | queue a `test_login` job; the page polls it like the dashboard |
| `GET /connector` | connector token state, URL, how to add it in Claude |
| `GET /connector/rotate` | confirmation before replacing the token |
| `POST /connector/token` | generate (or, confirmed, rotate) the token; shown once, in this answer |
| `GET /settings`, `POST /settings` | crawl interval and videos (`live_config.save`) |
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
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from athena.config import Settings
from athena.webapp import connector, dashboard, ilias, modules, settings, sheets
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


def create_site(
    sessions: async_sessionmaker[AsyncSession],
    data_dir: Path,
    tz: ZoneInfo,
    max_age_days: int = 14,
    crawl_interval_minutes: int = 180,
    load_settings: Callable[[], Settings] = Settings.load,
    csrf: Csrf | None = None,
) -> Starlette:
    """The ASGI app of the web app (everything but `/mcp`, see `athena.web`)."""
    site = Site(
        sessions,
        data_dir,
        tz,
        max_age_days=max_age_days,
        crawl_interval_minutes=crawl_interval_minutes,
        load_settings=load_settings,
        csrf=csrf or Csrf(),
    )

    def route(path: str, handler: Handler, methods: list[str] | None = None) -> Route:
        return Route(path, _bind(site, handler), methods=methods or ["GET"])

    async def forbidden(request: Request, _: Exception) -> Response:
        return site.render(request, "error.html", {"status": 403}, status_code=403)

    async def http_error(request: Request, exc: Exception) -> Response:
        status = exc.status_code if isinstance(exc, HTTPException) else 500
        return site.render(request, "error.html", {"status": status}, status_code=status)

    return Starlette(
        routes=[
            route("/", dashboard.dashboard),
            route("/crawl", dashboard.crawl_now, ["POST"]),
            route("/jobs/{job_id:int}", dashboard.job_fragment),
            route("/files/{file_id:int}", dashboard.document),
            route("/modules", modules.modules_page),
            route("/modules", modules.add, ["POST"]),
            route("/modules/{key}/delete", modules.confirm_delete),
            route("/modules/{key}/delete", modules.delete, ["POST"]),
            route("/sheets", sheets.sheets_page),
            route("/sheets/{item_id:int}", sheets.mark, ["POST"]),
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
