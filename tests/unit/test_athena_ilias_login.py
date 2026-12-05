"""`athena.ilias.login.check_login` against a fake ILIAS (never the real one)."""

import socket
from collections.abc import AsyncIterator

import pyotp
import pytest
from fake_ilias import FakeIlias

from athena.config import Settings
from athena.ilias import login
from athena.ilias.login import check_login

USER, PASSWORD = "uabcd", "p@ss w'rd$"
SECRET = pyotp.random_base32()


@pytest.fixture
async def ilias() -> AsyncIterator[FakeIlias]:
    fake = FakeIlias(USER, PASSWORD, SECRET)
    await fake.start()
    yield fake
    await fake.stop()


def settings_for(url: str, **values) -> Settings:
    defaults = {"ilias_username": USER, "ilias_password": PASSWORD, "ilias_totp_secret": SECRET}
    return Settings(_env_file=None, ilias_url=url, **(defaults | values))  # pyright: ignore[reportCallIssue]


async def test_login_with_totp(ilias):
    result = await check_login(settings_for(ilias.ilias_url))
    assert result == login.LoginResult(True, login.OK)
    assert ilias.logins == 1


async def test_login_without_totp(ilias):
    ilias.totp_secret = None
    result = await check_login(settings_for(ilias.ilias_url + "/", ilias_totp_secret=None))
    assert result.ok, result.message


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"ilias_password": "wrong"}, login.REJECTED),
        ({"ilias_username": "other"}, login.REJECTED),
        ({"ilias_totp_secret": pyotp.random_base32()}, login.REJECTED),  # another token
        ({"ilias_totp_secret": "not base32!"}, login.BAD_SECRET),
        ({"ilias_totp_secret": None}, login.TOTP_MISSING),
        ({"ilias_password": None}, login.NOT_CONFIGURED),
    ],
)
async def test_failures_in_plain_words(ilias, values, message):
    result = await check_login(settings_for(ilias.ilias_url, **values))
    assert result == login.LoginResult(False, message)
    assert ilias.logins == 0
    for secret in (PASSWORD, SECRET):
        assert secret not in result.message


async def test_unreachable():
    with socket.socket() as sock:  # a free port nobody listens on
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = await check_login(settings_for(f"http://localhost:{port}"))
    assert not result.ok
    assert result.message == login.UNREACHABLE.format(error="ClientConnectorError")


async def test_dashboard_not_logged_in(ilias):
    """The login dance completes, but ILIAS still shows its login link."""
    ilias.broken_sessions = True
    result = await check_login(settings_for(ilias.ilias_url))
    assert result == login.LoginResult(False, login.NOT_LOGGED_IN)


async def test_pferd_errors_and_unexpected_errors(monkeypatch):
    from PFERD.crawl import CrawlError

    async def entitlements(_settings):
        raise CrawlError("ILIAS Shibboleth entitlements changed!")

    monkeypatch.setattr(login, "_login", entitlements)
    result = await check_login(settings_for("http://localhost:1"))
    assert result.message == login.ILIAS_ERROR.format(
        error="ILIAS Shibboleth entitlements changed!"
    )

    async def broken(_settings):
        raise KeyError(PASSWORD)  # whatever an exception holds never reaches the message

    monkeypatch.setattr(login, "_login", broken)
    result = await check_login(settings_for("http://localhost:1"))
    assert result == login.LoginResult(False, login.UNEXPECTED.format(error="KeyError"))
