"""Settings (`/settings`): links to the ILIAS login and the connector, crawl interval and
videos (written with `live_config.save` into the env file), and the state of the
processes. Keys set in the Compose environment win and are shown read-only."""

import datetime as dt
import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from starlette.requests import Request
from starlette.responses import Response

from athena import env_file, jobs, live_config
from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.models import File, Job, JobKind, JobState
from athena.env_file import EnvFileError
from athena.health import (
    Beat,
    CrawlRecord,
    backup_problem,
    fmt_age,
    heartbeats,
    last_crawls,
    parse_time,
    worker_interval,
)
from athena.live_config import ConfigError
from athena.timefmt import fmt_past
from athena.webapp.documents import count_unreadable
from athena.webapp.site import Site, redirect
from athena.webapp.status import Sync, load_sync

log = get_logger("athena.webapp")

INTERVAL = "ATHENA_CRAWL_INTERVAL_MINUTES"
VIDEOS = "ATHENA_CRAWL_VIDEOS"
MAX_INTERVAL = 7 * 24 * 60
"""A week: a longer interval is almost certainly a typo."""
INTERVALS = {
    60: "Every hour",
    180: "Every 3 hours",
    360: "Every 6 hours",
    720: "Every 12 hours",
    1440: "Every day",
    0: "Off",
}
"""What the page offers; another value (set by hand) is listed as well."""
NOT_WRITABLE = "Not saved: there is no settings file (ATHENA_ENV_FILE) or it can't be written."
LABELS = {
    INTERVAL: "Sync interval",
    VIDEOS: "Download videos",
    "ATHENA_ILIAS_USERNAME": "KIT username",
    "ATHENA_ILIAS_PASSWORD": "Password",
    "ATHENA_ILIAS_TOTP_SECRET": "TOTP secret",
    "ATHENA_MCP_TOKEN": "Connector token",
}
"""Every live key (`live_config.LIVE_KEYS`), for the list of keys fixed in Compose."""


@dataclass(frozen=True)
class Fixed:
    key: str
    label: str
    value: str
    """The value for the interval and videos; for secrets and the login only "set"."""


@dataclass
class SettingsForm:
    interval: str = ""
    videos: bool = False
    errors: dict[str, str] = field(default_factory=dict[str, str])


def fixed_keys() -> list[Fixed]:
    found = []
    for key in sorted(live_config.overridden(), key=list(LABELS).index):
        value = "set"
        if key == INTERVAL:
            value = f"{os.environ[key]} min"
        elif key == VIDEOS:
            value = os.environ[key]
        found.append(Fixed(key, LABELS[key], value))
    return found


def current(site: Site) -> tuple[Settings | None, str | None]:
    try:
        return site.load_settings(), None
    except Exception as e:  # by name only: a validation message quotes values
        log.error("could not load the settings", error=type(e).__name__)
        return None, (
            "The settings can't be read: a value in the settings file is not valid. The log of "
            "the web process has the error."
        )


@dataclass(frozen=True)
class Line:
    """The state of a process: `state` is a CSS class (`warn`, `muted` or none)."""

    text: str
    state: str = ""
    note: str = ""


def worker_line(worker: Beat | None, now: dt.datetime) -> Line:
    if worker is None:
        return Line("Not seen yet", "muted")
    if not worker.alive(now):
        return Line("Not running", "warn", f"No sign of life for {fmt_age(worker.age(now))}")
    return Line("Syncing" if worker.data.get("state") == "crawling" else "Running")


def next_sync(worker: Beat | None, interval: int, now: dt.datetime, tz: ZoneInfo) -> str:
    if interval <= 0:
        return "Off"
    if worker is None or not worker.alive(now):
        return "Unknown"
    planned = parse_time(worker.data.get("next_crawl_at"))
    return fmt_past(planned, now, tz) if planned else "Unknown"


def backup_line(backup: Beat | None, now: dt.datetime, tz: ZoneInfo) -> Line:
    if backup is None:
        return Line("Not set up", "muted")
    last = parse_time(backup.data.get("last_success"))
    when = fmt_past(last, now, tz) if last else "Never"
    trouble = backup_problem(now, backup)
    if trouble is None:
        return Line(when, note=str(backup.data.get("file") or ""))
    if trouble.kind == "backup_failed":
        return Line("Failed", "warn", str(backup.data.get("error") or ""))
    return Line(when, "warn", "Overdue")


def interval_options(current: str) -> list[tuple[str, str]]:
    if not current:  # the settings can't be read
        return [("", "Unknown")]
    options = [(str(minutes), label) for minutes, label in INTERVALS.items()]
    if current not in dict(options):
        options.insert(0, (current, f"Every {current} min" if current.isdigit() else current))
    return options


def _token(settings: Settings | None) -> str | None:
    secret = settings.mcp_token if settings else None
    return secret.get_secret_value() if secret else None


UNKNOWN = Line("Unknown", "muted")


def login_tested(test: Job | None, last: CrawlRecord | None) -> bool:
    """A login test succeeded after the last sync: a failed sync is out of date."""
    if test is None or test.state != JobState.DONE or test.finished_at is None:
        return False
    return last is None or test.finished_at > last.at


def ilias_line(settings: Settings | None, sync: Sync | None, tested: bool) -> Line:
    if settings is None:
        return UNKNOWN
    if not settings.ilias_configured:
        return Line("Not set up", "warn")
    if sync is not None and sync.check_login and not tested:
        return Line("Check login", "warn")
    return Line("Login saved", "muted")


def claude_line(settings: Settings | None) -> Line:
    if settings is None:
        return UNKNOWN
    if live_config.usable_token(_token(settings)) is None:
        return Line("Not set up", "warn")
    return Line("Token set", "muted")


async def page(
    site: Site,
    request: Request,
    form: SettingsForm | None = None,
    error: str | None = None,
) -> Response:
    settings, load_error = current(site)
    if form is None:
        form = SettingsForm()
        if settings is not None:
            form.interval = str(settings.crawl_interval_minutes)
            form.videos = settings.crawl_videos
    now = site.now()
    async with site.sessions() as session:
        beats = await heartbeats(session)
        n_files = await session.scalar(select(func.count(File.id))) or 0
        n_unreadable = await count_unreadable(session)
        sync = await load_sync(session, now, site.tz)
        last, _ = await last_crawls(session)
        test = next(iter(await jobs.latest_jobs(session, JobKind.TEST_LOGIN, limit=1)), None)
    worker = beats.get("worker")
    fallback = settings.crawl_interval_minutes if settings else site.crawl_interval_minutes
    overridden = live_config.overridden()
    return await site.render(
        request,
        "settings.html",
        {
            "active": "settings",
            "form": form,
            "error": error or load_error,
            "fixed": fixed_keys(),
            "interval_fixed": INTERVAL in overridden,
            "videos_fixed": VIDEOS in overridden,
            "env_file": env_file.path(),
            "intervals": interval_options(form.interval),
            "ilias": ilias_line(settings, sync, login_tested(test, last)),
            "claude": claude_line(settings),
            "readable": settings is not None,
            "sync_header": sync,
            "worker": worker_line(worker, now),
            "next_sync": next_sync(worker, worker_interval(worker, fallback), now, site.tz),
            "backup": backup_line(beats.get("backup"), now, site.tz),
            "n_files": n_files,
            "n_unreadable": n_unreadable,
        },
        status_code=400 if (form.errors or error) else 200,
    )


async def settings_page(site: Site, request: Request) -> Response:
    return await page(site, request)


async def save(site: Site, request: Request) -> Response:
    data = await site.form(request)
    settings, load_error = current(site)
    if settings is None:
        return await page(site, request, error=load_error)
    overridden = live_config.overridden()
    form = SettingsForm(
        interval=str(data.get("interval") or "").strip(),
        videos=data.get("videos") == "on",
    )
    changes: dict[str, str | None] = {}
    # validated only when changed: a value outside the range written by hand into the
    # env file must not block the other setting
    if INTERVAL not in overridden and form.interval != str(settings.crawl_interval_minutes):
        try:
            interval = int(form.interval)
        except ValueError:
            form.errors["interval"] = "Enter whole minutes (0 = off)."
        else:
            if not 0 <= interval <= MAX_INTERVAL:
                form.errors["interval"] = f"Between 0 (off) and {MAX_INTERVAL} minutes."
            elif interval != settings.crawl_interval_minutes:
                changes[INTERVAL] = str(interval)
    if VIDEOS not in overridden and form.videos != settings.crawl_videos:
        changes[VIDEOS] = "true" if form.videos else "false"
    if form.errors:
        return await page(site, request, form)
    if not changes:
        return redirect("/settings", done="settings_unchanged")
    async with site.sessions() as session:
        try:
            await live_config.save(session, changes)
        except EnvFileError as e:
            log.error("could not write the env file", error=str(e))
            return await page(
                site,
                request,
                form,
                NOT_WRITABLE,
            )
        except ConfigError as e:
            return await page(site, request, form, f"Not saved: {e}")
    return redirect("/settings", done="settings_saved")
