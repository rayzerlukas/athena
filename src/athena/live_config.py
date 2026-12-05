"""Settings that change without a restart (#87).

The web app writes them into the env file (`ATHENA_ENV_FILE`, see `athena.env_file`):

| Setting | Read live by |
|---|---|
| `ATHENA_ILIAS_USERNAME`, `_PASSWORD`, `_TOTP_SECRET` | worker, before each crawl or job |
| `ATHENA_CRAWL_INTERVAL_MINUTES`, `ATHENA_CRAWL_VIDEOS` | worker, before each crawl or job |
| `ATHENA_MCP_TOKEN` | web process, on every `/mcp` request (cached until a file changes) |

The usual precedence still holds: a real environment variable (Compose `environment:`)
wins over the files, so a key set there can't be changed by the web app (`overridden`).
"""

import asyncio
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from athena import env_file
from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.models import Event, Source

log = get_logger("athena.live_config")

PREFIX = "ATHENA_"
LIVE_FIELDS = (
    "ilias_username",
    "ilias_password",
    "ilias_totp_secret",
    "crawl_interval_minutes",
    "crawl_videos",
    "mcp_token",
)
"""Settings re-read while athena runs; everything else needs a restart."""
WORKER_FIELDS = LIVE_FIELDS[:-1]
"""What the worker re-reads before each crawl or job."""
LIVE_KEYS = {PREFIX + field.upper(): field for field in LIVE_FIELDS}
"""Environment variable name -> settings field, for the keys the web app may write."""
TOKEN_KEY = "ATHENA_MCP_TOKEN"
MIN_TOKEN_LENGTH = 32
"""`secrets.token_urlsafe(32)` gives 43 characters. A shorter token (e.g. set by hand)
counts as no token: `/mcp` refuses every request (`usable_token`)."""
LOGGED_VALUES = {"ATHENA_CRAWL_INTERVAL_MINUTES", "ATHENA_CRAWL_VIDEOS"}
"""Keys whose new value goes into the `config_changed` event; of all others (secrets,
the KIT account) only the name is logged."""


def usable_token(value: str | None) -> str | None:
    """`value` without surrounding whitespace if it is a usable connector token (at least
    `MIN_TOKEN_LENGTH` characters), else None: no token, or one too short to trust."""
    token = (value or "").strip()
    return token if len(token) >= MIN_TOKEN_LENGTH else None


class ConfigError(ValueError):
    """A change the web app can't make: unknown key, invalid value, set by Compose."""


def reload(settings: Settings) -> Settings:
    """`settings` with the worker's live fields read again from the env files and the
    environment (same precedence as at start); all other fields stay as they are."""
    fresh = Settings.load()
    return settings.model_copy(update={f: getattr(fresh, f) for f in WORKER_FIELDS})


def changed_fields(old: Settings, new: Settings) -> list[str]:
    """Names of the live fields that differ (for logging; never the values)."""
    return [f for f in LIVE_FIELDS if getattr(old, f) != getattr(new, f)]


def overridden(keys: Mapping[str, Any] | None = None) -> set[str]:
    """Live keys set as real environment variables: they win over the env file, so the
    web app can't change them."""
    return {k for k in (LIVE_KEYS if keys is None else keys) if os.environ.get(k)}


def _validate(key: str, value: str) -> None:
    field = LIVE_KEYS[key]
    annotation: Any = Settings.model_fields[field].annotation
    try:
        parsed = TypeAdapter(annotation).validate_python(value)
    except ValidationError as e:
        raise ConfigError(f"{key}: invalid value") from e  # no value: it may be a secret
    if field == "crawl_interval_minutes" and parsed < 0:
        raise ConfigError(f"{key}: must be 0 (off) or more minutes")


async def save(
    session: AsyncSession, changes: Mapping[str, str | None], file: Path | None = None
) -> None:
    """Write live settings to the env file (`None` removes a key) and log a
    `config_changed` event (source `web`) without secret values.

    The only way the web app should write settings. Raises `ConfigError` for keys that
    aren't live settings, invalid values, keys set as real environment variables (the
    change would have no effect) and a connector token that is removed, empty or
    shorter than `MIN_TOKEN_LENGTH`; `env_file.EnvFileError` when there is no env file
    or it can't be written.
    """
    unknown = sorted(set(changes) - set(LIVE_KEYS))
    if unknown:
        raise ConfigError(f"not a live setting: {', '.join(unknown)}")
    fixed = sorted(overridden(changes))
    if fixed:
        raise ConfigError(f"set in the Compose environment, can't be changed here: {fixed}")
    for key, value in changes.items():
        if key == TOKEN_KEY and len(value or "") < MIN_TOKEN_LENGTH:
            # removing or emptying it would lock Claude out (`/mcp` refuses every
            # request without a token); a short one is easy to guess
            raise ConfigError(
                f"{TOKEN_KEY}: needs a new token of at least {MIN_TOKEN_LENGTH} characters"
            )
        if value:
            _validate(key, value)
    # the file first: an event must not claim a change that was never written
    await asyncio.to_thread(env_file.update, changes, file, allowed=LIVE_KEYS)
    log.info("configuration changed", keys=sorted(changes))
    values = {k: v for k, v in changes.items() if k in LOGGED_VALUES}
    session.add(
        Event(
            source=Source.WEB,
            action="config_changed",
            entity="config",
            data={"keys": sorted(changes), "values": values},
        )
    )
    try:
        await session.commit()
    except Exception:  # the change is saved and applies; only its log entry is missing
        log.exception("could not log the configuration change", keys=sorted(changes))
        await session.rollback()


class TokenSource:
    """`ATHENA_MCP_TOKEN` as it is now: read with `Settings.load()` (same precedence as at
    start) and cached until `.env` or the env file changes (modification time, size,
    inode; `env_file.update` replaces the file, so the inode always changes).

    If the files can't be loaded (e.g. an invalid value in them), the last good token
    stays in use until they change again.
    """

    def __init__(self) -> None:
        self._stamp: object = None
        self._token: str | None = None

    @staticmethod
    def _stamp_of(file: Path | None) -> tuple[int, int, int] | None:
        try:
            st = file.stat() if file else None
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino) if st else None

    def __call__(self) -> str | None:
        files = (Path(".env"), env_file.path())
        stamp = (os.environ.get("ATHENA_MCP_TOKEN"), *map(self._stamp_of, files))
        if stamp != self._stamp:
            first, self._stamp = self._stamp is None, stamp  # retried when a file changes
            try:
                secret = Settings.load().mcp_token
            except Exception as e:  # by name only: a validation message quotes values
                log.error(
                    "could not reload the settings, keeping the token", error=type(e).__name__
                )
                return self._token
            token = secret.get_secret_value() if secret else None
            if not first and token != self._token:
                log.info("connector token changed")
            self._token = token
        return self._token


current_token = TokenSource()
"""`current_token()`: the connector token right now (see `TokenSource`)."""
