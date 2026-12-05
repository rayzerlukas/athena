"""Settings (`/settings`): crawl interval and videos, written with `live_config.save`
into the env file. Keys set in the Compose environment win and are shown read-only."""

import os
from dataclasses import dataclass, field

from starlette.requests import Request
from starlette.responses import Response

from athena import env_file, live_config
from athena.common.logging import get_logger
from athena.config import Settings
from athena.env_file import EnvFileError
from athena.health import heartbeats, worker_interval
from athena.live_config import ConfigError
from athena.webapp.site import Site, redirect

log = get_logger("athena.webapp")

INTERVAL = "ATHENA_CRAWL_INTERVAL_MINUTES"
VIDEOS = "ATHENA_CRAWL_VIDEOS"
MAX_INTERVAL = 7 * 24 * 60
"""A week: a longer interval is almost certainly a typo."""
LABELS = {
    INTERVAL: "Crawl-Intervall",
    VIDEOS: "Videos herunterladen",
    "ATHENA_ILIAS_USERNAME": "ILIAS-Benutzername",
    "ATHENA_ILIAS_PASSWORD": "ILIAS-Passwort",
    "ATHENA_ILIAS_TOTP_SECRET": "TOTP-Secret",
    "ATHENA_MCP_TOKEN": "Connector-Token",
}
"""Every live key (`live_config.LIVE_KEYS`), for the list of keys fixed in Compose."""


@dataclass(frozen=True)
class Fixed:
    key: str
    label: str
    value: str
    """The value for the interval and videos; for secrets and the login only "gesetzt"."""


@dataclass
class SettingsForm:
    interval: str = ""
    videos: bool = False
    errors: dict[str, str] = field(default_factory=dict[str, str])


def fixed_keys() -> list[Fixed]:
    found = []
    for key in sorted(live_config.overridden(), key=list(LABELS).index):
        value = "gesetzt"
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
            "Die Einstellungen lassen sich nicht lesen (ungültiger Wert in der "
            "Einstellungsdatei oder in .env). Das Protokoll des Web-Prozesses nennt den Fehler."
        )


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
    async with site.sessions() as session:
        worker = (await heartbeats(session)).get("worker")
    fallback = settings.crawl_interval_minutes if settings else site.crawl_interval_minutes
    overridden = live_config.overridden()
    return site.render(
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
            "worker_interval": worker_interval(worker, fallback) if worker else None,
            "max_interval": MAX_INTERVAL,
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
            form.errors["interval"] = "Bitte eine ganze Zahl von Minuten angeben (0 = aus)."
        else:
            if not 0 <= interval <= MAX_INTERVAL:
                form.errors["interval"] = f"Zwischen 0 (aus) und {MAX_INTERVAL} Minuten."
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
                "Konnte nicht speichern: es gibt keine Einstellungsdatei (ATHENA_ENV_FILE) "
                "oder sie lässt sich nicht schreiben.",
            )
        except ConfigError as e:
            return await page(site, request, form, f"Konnte nicht speichern: {e}")
    return redirect("/settings", done="settings_saved")
