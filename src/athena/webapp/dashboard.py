"""The dashboard (`/`): what is wrong, the last crawl, "Jetzt crawlen", open sheets,
worker and backup, documents without text. Also the job fragment the page polls and
`/files/<id>` for the listed documents."""

import contextlib
import datetime as dt
from dataclasses import dataclass, field
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from athena import jobs
from athena.assignments import OpenSheet, open_sheets
from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.models import DocumentPage, Event, File, Job, JobKind, JobState, Module
from athena.health import (
    Beat,
    CrawlRecord,
    backup_problem,
    crawl_health,
    fmt_age,
    heartbeats,
    last_crawls,
    parse_time,
    problem,
    worker_interval,
)
from athena.live_config import usable_token
from athena.timefmt import fmt_date, relative_days
from athena.webapp.site import Site, not_found, path_id, redirect

log = get_logger("athena.webapp")

MAX_LISTED = 20
"""Documents listed per problem (the count is always shown)."""
MAX_ADDED = 10
"""New files of the last crawl listed by name."""
RECENT_JOB = dt.timedelta(hours=1)
"""A finished crawl job is shown this long after it ended."""
STUCK_AFTER = dt.timedelta(minutes=10)
"""A job still queued after this long: the worker doesn't take it (down?); the page
stops polling and says so."""
POLL_SECONDS = 2
STUCK = (
    "Der Worker nimmt den Auftrag nicht an. Läuft er? Er startet den {what}, sobald er "
    "wieder läuft."
)


def ago(value: dt.datetime, now: dt.datetime) -> str:
    minutes = int((now - value).total_seconds() // 60)
    if minutes < 1:
        return "gerade eben"
    if minutes < 60:
        return f"vor {minutes} min"
    if minutes < 48 * 60:
        return f"vor {minutes // 60} h"
    return f"vor {minutes // (24 * 60)} Tagen"


@dataclass(frozen=True)
class Alert:
    title: str
    text: str


def alerts(
    now: dt.datetime,
    tz: ZoneInfo,
    beats: dict[str, Beat],
    last: CrawlRecord | None,
    success_at: dt.datetime | None,
    interval: int,
) -> list[Alert]:
    """What the banner at the top says, in plain words: worker down or hanging, last
    crawl failed, data stale, backups failing."""
    found: list[Alert] = []
    worker = beats.get("worker")
    trouble = problem(now, worker, last.at if last else None, interval)
    if trouble is not None:
        title = "Worker läuft nicht" if trouble.kind == "worker_down" else "Crawl hängt"
        found.append(Alert(title, trouble.text))
    if last is not None and last.status != "ok":
        when = f"{fmt_date(last.at, tz)} ({ago(last.at, now)})"
        if last.status == "failed":
            text = (
                f"Der Crawl am {when} konnte nichts aus ILIAS herunterladen, z. B. weil die "
                "Anmeldung abgelehnt wurde oder ILIAS nicht erreichbar war. Die Unterlagen "
                "sind nicht aktuell."
            )
        else:
            text = (
                f"Der Crawl am {when} ist mit einem internen Fehler abgebrochen "
                f"({last.error or 'unbekannt'}). Die Unterlagen sind nicht aktuell."
            )
        found.append(Alert("Letzter Crawl fehlgeschlagen", text))
    elif trouble is None and success_at is not None:
        health = crawl_health(now, worker, last, success_at, interval)
        if health.stale:
            found.append(
                Alert(
                    "Unterlagen veraltet",
                    f"Der letzte erfolgreiche Crawl war {fmt_date(success_at, tz)} "
                    f"({ago(success_at, now)}).",
                )
            )
    if (backup := backup_problem(now, beats.get("backup"))) is not None:
        found.append(Alert("Backup", backup.text))
    return found


@dataclass(frozen=True)
class Line:
    """One line of the process list: `state` is a CSS class (`ok`, `warn`, `muted`)."""

    label: str
    state: str
    text: str
    detail: tuple[str, ...] = ()
    """Short parts (an age, a date, a file name), each kept on one line, shown
    separated by " · "; on a phone the line breaks between parts only."""
    note: str = ""
    """Free text that may wrap, e.g. an error."""


def worker_line(worker: Beat | None, interval: int, now: dt.datetime, tz: ZoneInfo) -> Line:
    if worker is None:
        return Line("Worker", "muted", "noch kein Lebenszeichen")
    age = fmt_age(worker.age(now))
    if not worker.alive(now):
        return Line("Worker", "warn", f"meldet sich seit {age} nicht")
    detail = [f"vor {age}"]
    if worker.data.get("state") == "crawling":
        detail.append("crawlt gerade")
    elif interval <= 0:
        detail.append("automatisches Crawlen ist aus")
    elif next_at := worker.data.get("next_crawl_at"):
        with contextlib.suppress(ValueError):
            detail.append(f"nächster Crawl {fmt_date(dt.datetime.fromisoformat(next_at), tz)}")
    return Line("Worker", "ok", "läuft", tuple(detail))


def backup_line(backup: Beat | None, now: dt.datetime, tz: ZoneInfo) -> Line:
    if backup is None:
        return Line("Backup", "muted", "nicht eingerichtet")
    trouble = backup_problem(now, backup)
    last = parse_time(backup.data.get("last_success"))
    when = f"letztes {fmt_date(last, tz)}" if last else "noch keins erfolgreich"
    if trouble is None:
        file = str(backup.data.get("file") or "")
        return Line("Backup", "ok", "ok", (when, file) if file else (when,))
    what = "fehlgeschlagen" if trouble.kind == "backup_failed" else "überfällig"
    if error := backup.data.get("error"):
        return Line("Backup", "warn", what, note=str(error))
    return Line("Backup", "warn", what, (when,))


@dataclass(frozen=True)
class CrawlView:
    when: str
    state: str
    label: str
    without_download: bool
    counts: str
    added: list[str] = field(default_factory=list[str])
    more_added: int = 0


CRAWL_LABELS = {"ok": "ok", "failed": "ILIAS-Download fehlgeschlagen"}


def crawl_view(event: Event | None, now: dt.datetime, tz: ZoneInfo) -> CrawlView | None:
    if event is None:
        return None
    data = event.data or {}
    status = str(data.get("status") or "?")
    label = CRAWL_LABELS.get(status) or f"Fehler ({data.get('error') or '?'})"
    counts = ""
    if status != "error":
        counts = (
            f"{data.get('added_count', 0)} neue, {data.get('changed_count', 0)} geänderte "
            f"Dateien · {data.get('extracted_count', 0)} Texte extrahiert"
        )
    added = list(data.get("added") or [])[:MAX_ADDED]
    return CrawlView(
        when=f"{fmt_date(event.created_at, tz)} ({ago(event.created_at, now)})",
        state="ok" if status == "ok" else "warn",
        label=label,
        without_download=data.get("download_ok") is None and status != "error",
        counts=counts,
        added=added,
        more_added=max(int(data.get("added_count") or 0) - len(added), 0),
    )


NOTES = {
    "no_credentials": (
        "Ohne ILIAS-Login wurde nichts heruntergeladen; nur vorhandene Dateien wurden erfasst."
    ),
    "no_modules": "Es sind keine Module angelegt, also gab es nichts herunterzuladen.",
}


@dataclass(frozen=True)
class JobView:
    id: int
    active: bool
    """Queued or running: the "Jetzt crawlen" button is disabled."""
    state: str
    """CSS class: `ok`, `warn`, `muted`."""
    title: str
    text: str = ""
    note: str = ""
    poll: bool = False
    """The page refreshes the box while the job waits (not too long) or runs."""


def job_view(job: Job, now: dt.datetime, tz: ZoneInfo) -> JobView:
    if job.kind == JobKind.TEST_LOGIN:
        return login_job_view(job, now, tz)
    if job.state == JobState.QUEUED:
        if now - job.requested_at > STUCK_AFTER:
            return JobView(job.id, True, "warn", "Crawl angefordert", STUCK.format(what="Crawl"))
        text = "wartet auf den Worker …"
        return JobView(job.id, True, "muted", "Crawl angefordert", text, poll=True)
    if job.state == JobState.RUNNING:
        step = jobs.PROGRESS.get(job.progress or "", "startet")
        return JobView(job.id, True, "muted", "Crawl läuft", f"{step} …", poll=True)
    when = fmt_date(job.finished_at, tz) if job.finished_at else ""
    if job.state == JobState.FAILED:
        return JobView(job.id, False, "warn", f"Crawl fehlgeschlagen ({when})", job.error or "")
    result = job.result or {}
    text = (
        f"{result.get('added_count', 0)} neue, {result.get('changed_count', 0)} geänderte "
        f"Dateien · {result.get('extracted_count', 0)} Texte extrahiert"
    )
    note = NOTES.get(str(result.get("note") or ""), "")
    return JobView(job.id, False, "ok", f"Crawl abgeschlossen ({when})", text, note)


def login_job_view(job: Job, now: dt.datetime, tz: ZoneInfo) -> JobView:
    """A `test_login` job (page ILIAS-Login): waiting, logging in, its result."""
    if job.state == JobState.QUEUED:
        if now - job.requested_at > STUCK_AFTER:
            text = STUCK.format(what="Login-Test")
            return JobView(job.id, True, "warn", "Login-Test angefordert", text)
        text = "wartet auf den Worker …"
        return JobView(job.id, True, "muted", "Login-Test angefordert", text, poll=True)
    if job.state == JobState.RUNNING:
        step = jobs.PROGRESS.get(job.progress or "", "startet")
        return JobView(job.id, True, "muted", "Login-Test läuft", f"{step} …", poll=True)
    when = fmt_date(job.finished_at, tz) if job.finished_at else ""
    if job.state == JobState.FAILED:
        return JobView(job.id, False, "warn", f"Login fehlgeschlagen ({when})", job.error or "")
    message = str((job.result or {}).get("message") or "")
    return JobView(job.id, False, "ok", f"Login erfolgreich ({when})", message)


def shown_job(job: Job | None, now: dt.datetime) -> bool:
    """Queued and running jobs, and finished ones for `RECENT_JOB`."""
    if job is None:
        return False
    if job.state in (JobState.QUEUED, JobState.RUNNING):
        return True
    return job.finished_at is not None and now - job.finished_at <= RECENT_JOB


@dataclass(frozen=True)
class Step:
    """One step of the setup checklist on a first start."""

    href: str
    title: str
    text: str
    done: bool


def setup_steps(settings: Settings | None, n_modules: int) -> list[Step]:
    """The checklist for a first start: ILIAS login, modules, connector. Empty when all
    three are done (or the settings can't be read: the settings page says why)."""
    if settings is None:
        return []
    steps = [
        Step(
            "/ilias",
            "ILIAS-Login",
            "Benutzername, Passwort und TOTP-Secret eintragen, dann den Login testen.",
            settings.ilias_configured,
        ),
        Step(
            "/modules",
            "Module",
            "Die Kurse anlegen, die athena aus ILIAS herunterladen soll.",
            n_modules > 0,
        ),
        Step(
            "/connector",
            "Connector",
            "Einen Token erzeugen und athena in Claude als Connector hinzufügen.",
            settings.mcp_token is not None
            and usable_token(settings.mcp_token.get_secret_value()) is not None,
        ),
    ]
    return [] if all(step.done for step in steps) else steps


NO_MODULES = (
    "Es sind keine Module angelegt, also gibt es nichts zu crawlen. Lege zuerst unter "
    "„Module“ die Kurse an, die athena aus ILIAS herunterladen soll."
)


def current_settings(site: Site) -> Settings | None:
    try:
        return site.load_settings()
    except Exception as e:  # by name only: a validation message quotes values
        log.error("could not load the settings", error=type(e).__name__)
        return None


@dataclass(frozen=True)
class SheetView:
    module: str
    sheet: str
    due: str
    urgent: bool


def sheet_views(sheets: list[OpenSheet], now: dt.datetime, tz: ZoneInfo) -> list[SheetView]:
    views = []
    for s in sheets:
        sheet = f"Blatt {s.number}" if s.number is not None else "Blatt"
        if s.due_at is None:
            views.append(SheetView(s.module_name, sheet, "", False))
            continue
        due = f"{fmt_date(s.due_at, tz)} ({relative_days(s.due_at, now, tz)})"
        views.append(SheetView(s.module_name, sheet, due, s.due_at - now <= dt.timedelta(days=1)))
    return views


async def documents_without_text(session: AsyncSession) -> tuple[list[File], int]:
    """Extracted files without any page with text (scans), first `MAX_LISTED` by path."""
    has_text = exists().where(DocumentPage.file_id == File.id, func.length(DocumentPage.text) > 0)
    cond = (File.text_sha256.is_not(None), File.extraction_error.is_(None), ~has_text)
    count = await session.scalar(select(func.count(File.id)).where(*cond)) or 0
    files = await session.scalars(select(File).where(*cond).order_by(File.path).limit(MAX_LISTED))
    return list(files.all()), count


async def documents_with_errors(session: AsyncSession) -> tuple[list[File], int]:
    cond = File.extraction_error.is_not(None)
    count = await session.scalar(select(func.count(File.id)).where(cond)) or 0
    files = await session.scalars(select(File).where(cond).order_by(File.path).limit(MAX_LISTED))
    return list(files.all()), count


async def dashboard(site: Site, request: Request) -> Response:
    now = site.now()
    async with site.sessions() as session:
        beats = await heartbeats(session)
        last, success_at = await last_crawls(session)
        event = await session.scalar(
            select(Event).where(Event.action == "crawl").order_by(Event.id.desc()).limit(1)
        )
        latest = next(iter(await jobs.latest_jobs(session, JobKind.CRAWL, limit=1)), None)
        sheets = await open_sheets(session, now, max_age_days=site.max_age_days)
        empty, n_empty = await documents_without_text(session)
        failed, n_failed = await documents_with_errors(session)
        n_files = await session.scalar(select(func.count(File.id))) or 0
        n_modules = await session.scalar(select(func.count(Module.key))) or 0
    settings = current_settings(site)
    worker = beats.get("worker")
    interval = worker_interval(worker, site.crawl_interval_minutes)
    job = job_view(latest, now, site.tz) if latest and shown_job(latest, now) else None
    return site.render(
        request,
        "dashboard.html",
        {
            "active": "dashboard",
            "alerts": alerts(now, site.tz, beats, last, success_at, interval),
            "setup": setup_steps(settings, n_modules),
            "crawl": crawl_view(event, now, site.tz),
            # without modules a crawl has nothing to do: the button is disabled (and the
            # POST refused); without a login it still indexes files already there
            "n_modules": n_modules,
            "no_login": settings is not None and not settings.ilias_configured,
            "job": job,
            "poll_seconds": POLL_SECONDS,
            "head_refresh": POLL_SECONDS * 2 if job and job.poll else None,
            "sheets": sheet_views(sheets, now, site.tz),
            "processes": [
                worker_line(worker, interval, now, site.tz),
                backup_line(beats.get("backup"), now, site.tz),
            ],
            "empty": empty,
            "n_empty": n_empty,
            "failed": failed,
            "n_failed": n_failed,
            "n_files": n_files,
            "today": fmt_date(now, site.tz, with_time=False),
        },
    )


async def crawl_now(site: Site, request: Request) -> Response:
    await site.form(request)
    async with site.sessions() as session:
        if not await session.scalar(select(func.count(Module.key))):
            return site.render(
                request, "error.html", {"status": 400, "detail": NO_MODULES}, status_code=400
            )
        try:
            await jobs.request_job(session, JobKind.CRAWL)
        except jobs.JobError:
            text = "Der Crawl ließ sich gerade nicht anfordern. Bitte gleich noch einmal versuchen."
            return site.render(
                request, "error.html", {"status": 503, "detail": text}, status_code=503
            )
    return redirect("/", done="crawl_requested")


async def job_fragment(site: Site, request: Request) -> Response:
    """The job box alone, for the dashboard's polling script."""
    job_id = path_id(request, "job_id")
    if job_id is None:
        raise not_found()
    async with site.sessions() as session:
        job = await jobs.get_job(session, job_id)
    if job is None:
        raise not_found()
    return site.render(
        request,
        "_job.html",
        {"job": job_view(job, site.now(), site.tz), "poll_seconds": POLL_SECONDS},
    )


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
