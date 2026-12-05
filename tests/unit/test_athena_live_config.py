"""`athena.live_config`: settings that change without a restart (#87)."""

import os

import pytest
from sqlalchemy import select

from athena import env_file, live_config
from athena.config import Settings
from athena.connector.app import BearerAuth
from athena.db.models import Event, Source
from athena.env_file import EnvFileError
from athena.live_config import ConfigError, TokenSource

TOKEN = "t" * 32


class AnyKey:
    """`allowed=` for tests that write arbitrary keys."""

    def __contains__(self, _key: object) -> bool:
        return True


def write(changes, file=None) -> None:
    env_file.update(changes, file, allowed=AnyKey())


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An empty env file as `ATHENA_ENV_FILE`, no live keys in the environment, no `.env`."""
    for key in [*live_config.LIVE_KEYS, "ATHENA_ENV_FILE"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    file = tmp_path / "config" / "athena.env"
    monkeypatch.setenv("ATHENA_ENV_FILE", str(file))
    return file


def test_reload_reads_live_fields_only(env, monkeypatch):
    started = Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None, database_url="postgresql+asyncpg://x/y", crawl_interval_minutes=180
    )
    write(
        {
            "ATHENA_ILIAS_USERNAME": "unew",
            "ATHENA_ILIAS_PASSWORD": "pw",
            "ATHENA_CRAWL_INTERVAL_MINUTES": "30",
            "ATHENA_CRAWL_VIDEOS": "true",
            "ATHENA_DATABASE_URL": "postgresql+asyncpg://other/db",  # needs a restart
        }
    )
    fresh = live_config.reload(started)
    assert (fresh.ilias_username, fresh.crawl_interval_minutes, fresh.crawl_videos) == (
        "unew",
        30,
        True,
    )
    assert fresh.ilias_password is not None and fresh.ilias_password.get_secret_value() == "pw"
    assert fresh.database_url == "postgresql+asyncpg://x/y"
    assert live_config.changed_fields(started, fresh) == [
        "ilias_username",
        "ilias_password",
        "crawl_interval_minutes",
        "crawl_videos",
    ]

    # a real environment variable wins over the file, as at start
    monkeypatch.setenv("ATHENA_CRAWL_INTERVAL_MINUTES", "5")
    assert live_config.reload(started).crawl_interval_minutes == 5
    assert live_config.overridden() == {"ATHENA_CRAWL_INTERVAL_MINUTES"}
    monkeypatch.setenv("ATHENA_ILIAS_USERNAME", "")  # empty counts as not set
    assert live_config.overridden() == {"ATHENA_CRAWL_INTERVAL_MINUTES"}


async def test_save_writes_the_file_and_logs_without_secrets(env, session):
    await live_config.save(
        session,
        {
            "ATHENA_ILIAS_USERNAME": "uabcd",
            "ATHENA_ILIAS_PASSWORD": "geheim pw",
            "ATHENA_ILIAS_TOTP_SECRET": "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
            "ATHENA_CRAWL_INTERVAL_MINUTES": "60",
            "ATHENA_CRAWL_VIDEOS": "false",
        },
    )
    await live_config.save(session, {"ATHENA_MCP_TOKEN": TOKEN, "ATHENA_ILIAS_USERNAME": None})
    assert env_file.read() == {
        "ATHENA_ILIAS_PASSWORD": "geheim pw",
        "ATHENA_ILIAS_TOTP_SECRET": "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
        "ATHENA_CRAWL_INTERVAL_MINUTES": "60",
        "ATHENA_CRAWL_VIDEOS": "false",
        "ATHENA_MCP_TOKEN": TOKEN,
    }
    events = (await session.scalars(select(Event).order_by(Event.id))).all()
    assert [(e.source, e.action) for e in events] == [(Source.WEB, "config_changed")] * 2
    assert events[0].data == {
        "keys": [
            "ATHENA_CRAWL_INTERVAL_MINUTES",
            "ATHENA_CRAWL_VIDEOS",
            "ATHENA_ILIAS_PASSWORD",
            "ATHENA_ILIAS_TOTP_SECRET",
            "ATHENA_ILIAS_USERNAME",
        ],
        "values": {"ATHENA_CRAWL_INTERVAL_MINUTES": "60", "ATHENA_CRAWL_VIDEOS": "false"},
    }
    logged = repr([e.data for e in events])
    for secret in ("geheim pw", "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", TOKEN, "uabcd"):
        assert secret not in logged


async def test_save_refuses_what_it_cannot_change(env, session, monkeypatch):
    write({"ATHENA_CRAWL_VIDEOS": "true"})
    refused = [
        ({"ATHENA_DATABASE_URL": "x"}, "not a live setting: ATHENA_DATABASE_URL"),
        ({"ATHENA_CRAWL_INTERVAL_MINUTES": "often"}, "invalid value"),
        ({"ATHENA_CRAWL_INTERVAL_MINUTES": "-1"}, "must be 0"),
        ({"ATHENA_CRAWL_VIDEOS": "maybe"}, "invalid value"),
    ]
    monkeypatch.setenv("ATHENA_MCP_TOKEN", "from-compose")
    refused.append(({"ATHENA_MCP_TOKEN": "new"}, "set in the Compose environment"))
    for changes, message in refused:
        with pytest.raises(ConfigError, match=message):
            await live_config.save(session, changes)
    assert env_file.read() == {"ATHENA_CRAWL_VIDEOS": "true"}
    assert (await session.scalars(select(Event))).all() == []

    monkeypatch.delenv("ATHENA_ENV_FILE")
    with pytest.raises(EnvFileError):
        await live_config.save(session, {"ATHENA_CRAWL_VIDEOS": "false"})


def test_token_is_read_live(env, monkeypatch):
    token = TokenSource()
    assert token() is None
    write({"ATHENA_MCP_TOKEN": "first"})
    assert token() == "first"
    assert token() == "first"  # cached: the file did not change
    write({"ATHENA_MCP_TOKEN": "rotated"})
    assert token() == "rotated"

    write({"ATHENA_CRAWL_INTERVAL_MINUTES": "x"})  # settings can't load
    assert token() == "rotated"  # the last good token stays
    write({"ATHENA_CRAWL_INTERVAL_MINUTES": None, "ATHENA_MCP_TOKEN": None})
    assert token() is None  # removed: nobody gets in

    monkeypatch.setenv("ATHENA_MCP_TOKEN", "from-compose")
    write({"ATHENA_MCP_TOKEN": "ignored"})
    assert token() == "from-compose"


def test_token_from_dot_env_without_env_file(env, monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE")
    token = TokenSource()
    dot_env = env.parent.parent / ".env"  # the working directory
    dot_env.write_text("ATHENA_MCP_TOKEN=local\n")
    assert token() == "local"
    assert os.environ.get("ATHENA_ENV_FILE") is None


async def test_bearer_auth_follows_a_rotated_token():
    current = {"token": "old"}
    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    auth = BearerAuth(app, lambda: current["token"])

    async def status(token: str) -> int:
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        async def receive():
            return {"type": "http.request", "body": b""}

        headers = [(b"authorization", f"Bearer {token}".encode())]
        await auth({"type": "http", "path": "/mcp", "headers": headers}, receive, send)
        return sent[0]["status"]

    assert await status("old") == 200
    current["token"] = "new"
    assert (await status("old"), await status("new")) == (401, 200)
    current["token"] = None  # no token configured any more: everything is refused
    assert await status("new") == 401
    assert seen == ["/mcp", "/mcp"]


def test_web_app_needs_a_token_now(sessions, tmp_path):
    from athena.web import create_web_app

    with pytest.raises(ValueError, match="ATHENA_MCP_TOKEN is required"):
        create_web_app(sessions, tmp_path, token=lambda: None)
    assert create_web_app(sessions, tmp_path, token=lambda: "tok") is not None


async def test_save_refuses_a_missing_or_short_token(env, session):
    """Removing or emptying the token would lock Claude out; a short one is guessable."""
    for value in (None, "", "x" * 31):
        with pytest.raises(ConfigError, match="at least 32 characters"):
            await live_config.save(session, {"ATHENA_MCP_TOKEN": value})
    assert env_file.read() == {}


async def test_save_keeps_the_change_when_logging_fails(env, session, monkeypatch):
    async def broken_commit():
        raise ConnectionError("database down")

    monkeypatch.setattr(session, "commit", broken_commit)
    await live_config.save(session, {"ATHENA_CRAWL_VIDEOS": "true"})  # no exception
    assert env_file.read() == {"ATHENA_CRAWL_VIDEOS": "true"}


async def test_save_reports_an_unwritable_file(env, session, monkeypatch):
    def broken_replace(*_args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(env_file.os, "replace", broken_replace)
    with pytest.raises(EnvFileError, match=r"Permission denied.*uid 1000"):
        await live_config.save(session, {"ATHENA_CRAWL_VIDEOS": "true"})
    assert (await session.scalars(select(Event))).all() == []
