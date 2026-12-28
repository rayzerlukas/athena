"""ILIAS login (`/ilias`): username, password and TOTP secret, written with
`live_config.save` into the env file, and the "Test login" button (a `test_login`
job for the worker, polled like the overview's crawl job).

Secrets are never sent back to the browser: the page only says whether one is
saved. An empty field keeps the current value; the TOTP secret can be removed with
its own checkbox. Keys set in the Compose environment are shown read-only.
"""

import binascii
import datetime as dt
import re
from dataclasses import dataclass, field

from pyotp.totp import TOTP as Totp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import Response

from athena import env_file, jobs, live_config
from athena.common.logging import get_logger
from athena.db.models import Event, Job, JobKind
from athena.env_file import EnvFileError
from athena.health import heartbeats
from athena.live_config import ConfigError
from athena.webapp.settings import NOT_WRITABLE, current, fixed_keys
from athena.webapp.site import Site, redirect
from athena.webapp.status import POLL_SECONDS, job_view, shown_job

log = get_logger("athena.webapp")

USERNAME = "ATHENA_ILIAS_USERNAME"
PASSWORD = "ATHENA_ILIAS_PASSWORD"
TOTP = "ATHENA_ILIAS_TOTP_SECRET"
KEYS = (USERNAME, PASSWORD, TOTP)
MIN_TOTP_LENGTH = 23
"""Base32 characters: pyotp needs at least 112 bits; KIT's secrets have 32 characters."""
_BASE32 = re.compile(r"[A-Z2-7]+=*")
_SEPARATORS = re.compile(r"[\s-]+")


def normalize_totp(value: str) -> str:
    """The secret as pyotp wants it: without spaces or dashes (authenticator apps group
    it in blocks of four), upper case. `ValueError` with a message for the page if it isn't a
    usable base32 secret (what pyotp, and so the worker, can use)."""
    secret = _SEPARATORS.sub("", value).upper()
    if secret.isdigit() and len(secret) <= 8:
        raise ValueError(
            "This is a one-time code, not the secret: the secret is the long key below the QR code."
        )
    if not _BASE32.fullmatch(secret):
        raise ValueError("Not a TOTP secret: only the letters A to Z and the digits 2 to 7.")
    secret = secret.rstrip("=")  # pyotp pads it itself
    if len(secret) < MIN_TOTP_LENGTH:
        raise ValueError(f"Too short: a TOTP secret has at least {MIN_TOTP_LENGTH} characters.")
    try:
        Totp(secret).now()
    except (binascii.Error, ValueError) as e:
        raise ValueError("Not a TOTP secret: a part is missing or too much.") from e
    return secret


@dataclass
class LoginForm:
    username: str = ""
    errors: dict[str, str] = field(default_factory=dict[str, str])


async def login_changed_at(session: AsyncSession) -> dt.datetime | None:
    """When the web app last saved a part of the login."""
    changes = await session.execute(
        select(Event.created_at, Event.data)
        .where(Event.action == "config_changed")
        .order_by(Event.id.desc())
    )
    return next((at for at, data in changes if set(KEYS) & set(data.get("keys") or [])), None)


def tested_at(job: Job) -> dt.datetime:
    return job.started_at or job.requested_at


async def page(
    site: Site,
    request: Request,
    form: LoginForm | None = None,
    error: str | None = None,
) -> Response:
    settings, load_error = current(site)
    overridden = live_config.overridden() & set(KEYS)
    if form is None:
        form = LoginForm(username=(settings.ilias_username or "") if settings else "")
    async with site.sessions() as session:
        latest = next(iter(await jobs.latest_jobs(session, JobKind.TEST_LOGIN, limit=1)), None)
        worker = (await heartbeats(session)).get("worker")
        changed_at = await login_changed_at(session)
    now = site.now()
    job = job_view(latest, worker, now) if latest and shown_job(latest, now) else None
    if latest and job and not job.active and changed_at and changed_at > tested_at(latest):
        job = None  # the result is about the login before the change
    state = {
        PASSWORD: bool(settings and settings.ilias_password),
        TOTP: bool(settings and settings.ilias_totp_secret),
    }
    return await site.render(
        request,
        "ilias.html",
        {
            "active": "settings",
            "form": form,
            "error": error or load_error,
            "password_set": state[PASSWORD],
            "totp_set": state[TOTP],
            "configured": bool(settings and settings.ilias_configured),
            "fixed": [f for f in fixed_keys() if f.key in KEYS],
            "username_fixed": USERNAME in overridden,
            "password_fixed": PASSWORD in overridden,
            "totp_fixed": TOTP in overridden,
            "all_fixed": overridden == set(KEYS),
            "env_file": env_file.path(),
            "job": job,
            "poll_seconds": POLL_SECONDS,
            "head_refresh": POLL_SECONDS * 2 if job and job.poll else None,
        },
        status_code=400 if (form.errors or error) else 200,
    )


async def ilias_page(site: Site, request: Request) -> Response:
    return await page(site, request)


def _storable(value: str) -> bool:
    """Whether the env file can hold `value` (no line breaks, no `${`)."""
    try:
        env_file.quote(value)
    except EnvFileError:
        return False
    return True


def _value(data: object) -> str:
    return data.strip() if isinstance(data, str) else ""


async def save(site: Site, request: Request) -> Response:
    data = await site.form(request)
    settings, load_error = current(site)
    if settings is None:
        return await page(site, request, error=load_error)
    overridden = live_config.overridden() & set(KEYS)
    form = LoginForm(username=_value(data.get("username")))
    password = data.get("password")
    password = password if isinstance(password, str) else ""  # spaces may belong to it
    totp = _value(data.get("totp"))
    clear_totp = data.get("clear_totp") == "on"

    changes: dict[str, str | None] = {}
    if USERNAME not in overridden and form.username and form.username != settings.ilias_username:
        if any(c.isspace() for c in form.username):
            form.errors["username"] = "A username has no spaces."
        elif not _storable(form.username):
            form.errors["username"] = "athena can't save a username with ${."
        else:
            changes[USERNAME] = form.username
    # only spaces counts as empty (keep the current password), like an empty field
    if PASSWORD not in overridden and password.strip():
        if not _storable(password):
            form.errors["password"] = "athena can't save a password with a line break or ${."
        else:
            changes[PASSWORD] = password
    if TOTP not in overridden:
        if totp and clear_totp:
            form.errors["totp"] = "Either enter a new secret or remove it."
        elif totp:
            try:
                changes[TOTP] = normalize_totp(totp)
            except ValueError as e:
                form.errors["totp"] = str(e)
        elif clear_totp and settings.ilias_totp_secret is not None:
            changes[TOTP] = None
    if form.errors:
        return await page(site, request, form)
    if not changes:
        return redirect("/ilias", done="settings_unchanged")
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
    return redirect("/ilias", done="login_saved")


async def request_login_test(site: Site, request: Request) -> Response:
    """Queue a `test_login` job; the page then polls it like the overview's crawl."""
    await site.form(request)
    async with site.sessions() as session:
        try:
            await jobs.request_job(session, JobKind.TEST_LOGIN)
        except jobs.JobError:
            text = "The login test could not be requested. Try again in a moment."
            return await site.render(
                request, "error.html", {"status": 503, "detail": text}, status_code=503
            )
    return redirect("/ilias")
