import pyotp
import pytest
from PFERD.auth import AUTHENTICATORS, AuthError
from PFERD.config import Config
from PFERD.pferd import Pferd

from athena.config import Settings
from athena.db.models import Module
from athena.ilias.auth import CredentialsAuthenticator, TotpAuthenticator
from athena.ilias.crawl import (
    CREDENTIALS_TYPE,
    NO_TOTP_TYPE,
    TOTP_TYPE,
    build_config,
    crawl_targets,
    crawler_names,
    register_authenticators,
)

SECRET = pyotp.random_base32()


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path,
        "ilias_username": "uabcd",
        "ilias_password": "pw",
        "ilias_totp_secret": SECRET,
    } | overrides
    return Settings(_env_file=None, **values)


def modules() -> list[Module]:
    return [
        Module(key="os", name="Betriebssysteme", ilias_refs=[111]),
        Module(key="la", name="Lineare Algebra", ilias_refs=[222]),
        Module(key="seminar", name="Seminar", ilias_refs=[]),  # no ILIAS course
    ]


async def test_totp_authenticator_returns_current_code():
    auth = TotpAuthenticator("tfa", SECRET.lower())  # case and spaces are tolerated
    assert await auth.password() == pyotp.TOTP(SECRET).now()
    with pytest.raises(AuthError):
        auth.invalidate_password()


def test_totp_authenticator_rejects_invalid_secret():
    with pytest.raises(AuthError, match="base32"):
        TotpAuthenticator("tfa", "not a secret!")


async def test_credentials_authenticator_never_prompts():
    auth = CredentialsAuthenticator("auth", "uabcd", "pw")
    assert await auth.credentials() == ("uabcd", "pw")
    with pytest.raises(AuthError):
        auth.invalidate_credentials()


def test_crawl_targets_only_modules_with_ilias_ref(tmp_path):
    targets = crawl_targets(modules(), tmp_path)
    assert [(t.name, t.ilias_ref) for t in targets] == [("la", 222), ("os", 111)]
    assert targets[1].output_dir == tmp_path / "os"
    assert [t.module_key for t in crawl_targets(modules(), tmp_path, {"la"})] == ["la"]


def test_crawl_targets_for_a_module_with_several_courses(tmp_path):
    ti = Module(key="ti", name="TI", ilias_refs=[1, 2])
    targets = crawl_targets([ti], tmp_path)
    assert [(t.name, t.ilias_ref, t.output_dir) for t in targets] == [
        ("ti.1", 1, tmp_path / "ti" / "1"),
        ("ti.2", 2, tmp_path / "ti" / "2"),
    ]
    parser = build_config(make_settings(tmp_path), targets)
    assert parser["crawl:ti.1"]["target"] == "1"
    assert parser["crawl:ti.2"]["output_dir"] == str(tmp_path / "ti" / "2")


async def test_crawler_names_never_collide(tmp_path):
    """Found in review: `la` with refs 1, 2 and a module `la-1` both crawled as `la-1`,
    so their saved pages (and deadlines) mixed."""
    mods = [
        Module(key="la", name="LA", ilias_refs=[1, 2]),
        Module(key="la-1", name="X", ilias_refs=[3]),
    ]
    targets = crawl_targets(mods, tmp_path)
    names = [t.name for t in targets]
    assert names == ["la.1", "la.2", "la-1"] and len(set(names)) == len(names)
    assert crawler_names("la", [1, 2]) == {1: "la.1", 2: "la.2"}
    assert crawler_names("la-1", [3]) == {3: "la-1"}

    # PFERD accepts the names and keeps them as the folders of the saved pages
    settings = make_settings(tmp_path)
    register_authenticators(settings)
    pferd = Pferd(Config(build_config(settings, targets)), None, None)
    pferd._load_authenticators()
    pferd._load_crawlers()
    dump_dirs = {c._dump_dir.parent.name for c in pferd._crawlers.values()}
    assert dump_dirs == {"la.1", "la.2", "la-1"}


def test_build_config_is_headless_and_polite(tmp_path):
    settings = make_settings(tmp_path)
    parser = build_config(settings, crawl_targets(modules(), tmp_path))

    os_section = parser["crawl:os"]
    assert os_section["type"] == "kit-ilias-web"
    assert os_section["target"] == "111"
    assert os_section["tfa_auth"] == "auth:athena-tfa"
    assert os_section["on_conflict"] == "no-delete"  # never prompts
    assert os_section["videos"] == "no"
    assert parser["auth:athena"]["type"] == CREDENTIALS_TYPE
    assert parser[parser.default_section]["check_for_updates"] == "no"


def test_build_config_without_totp(tmp_path):
    """Without `tfa_auth` PFERD would prompt on stdin when KIT asks for a code; in the
    container that would never return and the worker would hang."""
    settings = make_settings(tmp_path, ilias_totp_secret=None)
    parser = build_config(settings, crawl_targets(modules(), tmp_path))
    assert parser["auth:athena-tfa"]["type"] == NO_TOTP_TYPE
    assert parser["crawl:os"]["tfa_auth"] == "auth:athena-tfa"


async def test_crawl_login_without_totp_secret_fails_cleanly(tmp_path):
    """The crawl's own login (PFERD config, authenticators, Shibboleth) against a fake
    ILIAS that requires a TOTP code: a clean `TotpMissing`, no prompt, no hang."""
    import asyncio

    import aiohttp
    from fake_ilias import FakeIlias

    from athena.ilias.auth import TotpMissing

    fake = FakeIlias("uabcd", "pw", pyotp.random_base32())
    await fake.start()
    try:
        settings = make_settings(tmp_path, ilias_totp_secret=None)
        register_authenticators(settings)
        pferd = Pferd(
            Config(build_config(settings, crawl_targets(modules(), tmp_path))), None, None
        )
        pferd._load_authenticators()
        pferd._load_crawlers()
        login = pferd._crawlers["crawl:os"]._shibboleth_login
        login._ilias_url = fake.ilias_url  # the crawler is fixed to KIT's ILIAS
        async with aiohttp.ClientSession() as session:
            with pytest.raises(TotpMissing):
                await asyncio.wait_for(login.login(session), 10)
    finally:
        await fake.stop()
    assert fake.logins == 0


async def test_pferd_loads_our_config_and_authenticators(tmp_path):
    settings = make_settings(tmp_path)
    targets = crawl_targets(modules(), tmp_path)
    register_authenticators(settings)
    assert {CREDENTIALS_TYPE, TOTP_TYPE} <= AUTHENTICATORS.keys()

    pferd = Pferd(Config(build_config(settings, targets)), None, None)
    pferd._load_authenticators()  # what pferd.run() does first, without network access
    pferd._load_crawlers()
    assert set(pferd._crawlers) == {"crawl:os", "crawl:la"}
    assert await pferd._authenticators["auth:athena-tfa"].password() == pyotp.TOTP(SECRET).now()


def test_register_requires_credentials(tmp_path):
    with pytest.raises(RuntimeError, match="credentials missing"):
        register_authenticators(make_settings(tmp_path, ilias_password=None))


def test_relative_data_dir_is_not_nested(tmp_path, monkeypatch):
    """A relative ATHENA_DATA_DIR=data puts files in data/<module>, not in data/data/."""
    monkeypatch.chdir(tmp_path)
    settings = make_settings(tmp_path, data_dir="data")
    targets = crawl_targets(modules(), settings.data_dir)
    parser = build_config(settings, targets)

    expected = tmp_path.resolve() / "data" / "os"
    assert targets[1].output_dir == expected
    assert parser["crawl:os"]["output_dir"] == str(expected)
    assert parser[parser.default_section]["working_dir"] == str(tmp_path.resolve() / "data")

    # what PFERD does: working_dir / output_dir
    pferd = Pferd(Config(parser), None, None)
    register_authenticators(settings)
    pferd._load_authenticators()
    pferd._load_crawlers()
    resolved = pferd._crawlers["crawl:os"]._output_dir._root
    assert resolved == expected
    # crawled pages are saved below the data dir (hidden), where exercises.py reads them
    dump_dir = pferd._crawlers["crawl:os"]._dump_dir
    assert dump_dir.parent.parent == tmp_path.resolve() / "data" / ".pferd-pages"
    assert dump_dir.parent.name == "os"
