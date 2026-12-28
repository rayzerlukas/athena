"""The overview (`/`): open sheets and progress per module, the state of syncing, what is
wrong, and the setup steps on a first start. Also the job line the page polls and
`/files/<id>`."""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from athena import jobs
from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.models import File, Item, ItemKind, JobKind, Module
from athena.health import heartbeats, last_crawls, last_download_at, worker_interval
from athena.live_config import usable_token
from athena.timefmt import fmt_when
from athena.webapp.site import Site, not_found, path_id, redirect
from athena.webapp.status import POLL_SECONDS, Alert, alerts, job_view, load_sync, sync_state

log = get_logger("athena.webapp")

SOON = dt.timedelta(days=1)
"""The owl is wide awake when a sheet is due today or tomorrow."""


@dataclass(frozen=True)
class SheetView:
    label: str
    due: str
    """Empty without a deadline."""


@dataclass(frozen=True)
class ModuleView:
    key: str
    name: str
    finished: int
    total: int
    open: list[SheetView]


def sheet_label(item: Item) -> str:
    return f"Sheet {item.number}" if item.number is not None else (item.title or "Sheet")


async def load_sheets(session: AsyncSession) -> list[tuple[Module, list[Item]]]:
    """Every module by key, with its sheets by number."""
    modules = (await session.scalars(select(Module).order_by(Module.key))).all()
    items = await session.scalars(
        select(Item)
        .where(Item.kind == ItemKind.EXERCISE_SHEET)
        .order_by(Item.number.asc().nulls_last(), Item.id)
    )
    by_module: dict[int, list[Item]] = {}
    for item in items:
        by_module.setdefault(item.module_id, []).append(item)
    return [(module, by_module.get(module.id, [])) for module in modules]


def module_views(
    sheets: list[tuple[Module, list[Item]]],
    now: dt.datetime,
    tz: ZoneInfo,
    is_finished: Callable[[Item], bool],
) -> list[ModuleView]:
    """The modules by their next deadline; those without one, then those without open
    sheets, come last."""

    def due(item: Item) -> dt.datetime:
        return item.due_at or dt.datetime.max.replace(tzinfo=dt.UTC)

    found: list[tuple[tuple[int, dt.datetime], ModuleView]] = []
    for module, items in sheets:
        still_open = sorted((i for i in items if not is_finished(i)), key=due)
        views = [
            SheetView(sheet_label(i), fmt_when(i.due_at, now, tz) if i.due_at else "")
            for i in still_open
        ]
        finished = len(items) - len(still_open)
        order = (0, due(still_open[0])) if still_open else (1, now)
        found.append((order, ModuleView(module.key, module.name, finished, len(items), views)))
    return [view for _, view in sorted(found, key=lambda pair: pair[0])]


def mood(open_items: list[Item], syncing: bool, now: dt.datetime, tz: ZoneInfo) -> str:
    """The owl: `read` while syncing, `sleep` with nothing open, `up` when a sheet is due
    today or tomorrow, else `calm`."""
    if syncing:
        return "read"
    if not open_items:
        return "sleep"
    last_day = (now + SOON).astimezone(tz).date()
    due = [i.due_at.astimezone(tz).date() for i in open_items if i.due_at]
    return "up" if any(day <= last_day for day in due) else "calm"


@dataclass(frozen=True)
class Step:
    """One step of the setup on a first start."""

    href: str
    title: str
    action: str
    done: bool


def setup_steps(settings: Settings | None, n_modules: int) -> list[Step]:
    """The steps of a first start: ILIAS login, modules, connector. Empty when all three
    are done (or the settings can't be read: the settings page says why)."""
    if settings is None:
        return []
    token = settings.mcp_token.get_secret_value() if settings.mcp_token else None
    steps = [
        Step("/ilias", "ILIAS login", "Log in to ILIAS", settings.ilias_configured),
        Step("/modules", "Modules", "Add modules", n_modules > 0),
        Step("/connector", "Claude", "Connect Claude", usable_token(token) is not None),
    ]
    return [] if all(step.done for step in steps) else steps


NO_MODULES = "There are no modules, so there is nothing to sync. Add one first."


def current_settings(site: Site) -> Settings | None:
    try:
        return site.load_settings()
    except Exception as e:  # by name only: a validation message quotes values
        log.error("could not load the settings", error=type(e).__name__)
        return None


async def dashboard(site: Site, request: Request) -> Response:
    now = site.now()
    async with site.sessions() as session:
        beats = await heartbeats(session)
        last, success_at = await last_crawls(session)
        latest = next(iter(await jobs.latest_jobs(session, JobKind.CRAWL, limit=1)), None)
        sheets = await load_sheets(session)
        synced_at = await last_download_at(session)
        has_files = await session.scalar(select(File.id).limit(1)) is not None
    worker = beats.get("worker")
    interval = worker_interval(worker, site.crawl_interval_minutes)
    sync = sync_state(now, site.tz, latest, worker, last, synced_at)
    settings = current_settings(site)
    steps = setup_steps(settings, len(sheets))
    open_items = [i for _, items in sheets for i in items if not site.finished(i, now)]
    # Nothing here yet. The worker crawls right after its start, without a login or modules
    # too: such a crawl is no sync (`sync_state`), and while it runs the setup stays. Files
    # indexed without a download are never hidden behind the setup.
    fresh = not has_files and (sync.state == "none" or (sync.poll and synced_at is None))
    found = alerts(now, site.tz, beats, last, success_at, interval)
    if settings is None:
        found.insert(0, Alert("Settings", "The settings file has a value that is not valid."))
    return await site.render(
        request,
        "dashboard.html",
        {
            "active": "overview",
            "sync_header": None,  # the page itself shows it
            "sync": sync,
            "alerts": found,
            "setup": steps,
            "next_step": next((s for s in steps if not s.done), None),
            "steps_left": sum(not s.done for s in steps),
            "first_start": fresh and bool(steps),
            "ready": fresh and sync.state == "none" and settings is not None and not steps,
            "modules": module_views(sheets, now, site.tz, lambda i: site.finished(i, now)),
            "n_open": len(open_items),
            "mood": mood(open_items, sync.state == "run", now, site.tz),
            "poll_seconds": POLL_SECONDS,
            "head_refresh": POLL_SECONDS * 2 if sync.poll or (sync.job and sync.job.poll) else None,
        },
    )


async def crawl_now(site: Site, request: Request) -> Response:
    await site.form(request)
    async with site.sessions() as session:
        if not await session.scalar(select(func.count(Module.key))):
            return await site.render(
                request, "error.html", {"status": 400, "detail": NO_MODULES}, status_code=400
            )
        try:
            await jobs.request_job(session, JobKind.CRAWL)
        except jobs.JobError:
            text = "The sync could not be requested. Try again in a moment."
            return await site.render(
                request, "error.html", {"status": 503, "detail": text}, status_code=503
            )
    return redirect("/")


async def job_fragment(site: Site, request: Request) -> Response:
    """The job line alone, for the polling script."""
    job_id = path_id(request, "job_id")
    if job_id is None:
        raise not_found()
    async with site.sessions() as session:
        job = await jobs.get_job(session, job_id)
        worker = (await heartbeats(session)).get("worker")
    if job is None:
        raise not_found()
    return await site.render(
        request,
        "_job.html",
        {
            "job": job_view(job, worker, site.now()),
            "poll_seconds": POLL_SECONDS,
            "sync_header": None,
        },
    )


async def sync_fragment(site: Site, request: Request) -> Response:
    """The line of a scheduled crawl, for the polling script: once it no longer polls,
    the script reloads the overview."""
    async with site.sessions() as session:
        sync = await load_sync(session, site.now(), site.tz)
    context = {"sync": sync, "job": sync.job if sync else None, "poll_seconds": POLL_SECONDS}
    return await site.render(request, "_sync.html", context | {"sync_header": None})


async def document(site: Site, request: Request) -> Response:
    """A file from the index, only inside the data directory."""
    file_id = path_id(request, "file_id")
    if file_id is None:
        raise not_found()
    async with site.sessions() as session:
        file = await session.get(File, file_id)
    if file is None:
        raise not_found()
    root = site.data_dir.resolve()
    path = (root / file.path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise not_found()
    # PDFs inline, so the browser's viewer opens them and honours #page=N; everything
    # else (e.g. downloaded HTML) as a download, so nothing from ILIAS runs on this site
    kind = "inline" if path.suffix.lower() == ".pdf" else "attachment"
    headers = {
        "Content-Disposition": f"{kind}; filename*=UTF-8''{quote(path.name)}",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(path, headers=headers)
