import pyotp
import pytest
from PFERD.auth import AUTHENTICATORS, AuthError
from PFERD.config import Config
from PFERD.pferd import Pferd

from athena.config import Settings
from athena.ilias.auth import CredentialsAuthenticator, TotpAuthenticator
from athena.ilias.crawl import (
    CREDENTIALS_TYPE,
    TOTP_TYPE,
    build_config,
    crawl_targets,
    register_authenticators,
)
from athena.semester import Semester

SECRET = pyotp.random_base32()


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path,
        "ilias_username": "uabcd",
        "ilias_password": "pw",
        "ilias_totp_secret": SECRET,
    } | overrides
    return Settings(_env_file=None, **values)


def semester() -> Semester:
    return Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [
                {"id": "os", "name": "Betriebssysteme", "ilias_ref": 111},
                {"id": "la", "name": "Lineare Algebra", "ilias_ref": 222},
                {"id": "seminar", "name": "Seminar"},  # no ILIAS course
            ],
        }
    )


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
    targets = crawl_targets([semester()], tmp_path)
    assert [(t.name, t.ilias_ref) for t in targets] == [("ws25-os", 111), ("ws25-la", 222)]
    assert targets[0].output_dir == tmp_path / "ws25" / "os"
    assert [t.module_id for t in crawl_targets([semester()], tmp_path, {"la"})] == ["la"]


def test_crawl_targets_for_a_module_with_several_courses(tmp_path):
    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [
                {"id": "ti", "name": "TI", "ilias_ref": [{"ref": 1, "folder": "DT"}, 2]},
            ],
        }
    )
    targets = crawl_targets([sem], tmp_path)
    assert [(t.name, t.ilias_ref, t.output_dir) for t in targets] == [
        ("ws25-ti-DT", 1, tmp_path / "ws25" / "ti" / "DT"),
        ("ws25-ti-2", 2, tmp_path / "ws25" / "ti" / "2"),
    ]
    parser = build_config(make_settings(tmp_path), targets)
    assert parser["crawl:ws25-ti-DT"]["target"] == "1"
    assert parser["crawl:ws25-ti-2"]["output_dir"] == str(tmp_path / "ws25" / "ti" / "2")


def test_build_config_is_headless_and_polite(tmp_path):
    settings = make_settings(tmp_path)
    parser = build_config(settings, crawl_targets([semester()], tmp_path))

    os_section = parser["crawl:ws25-os"]
    assert os_section["type"] == "kit-ilias-web"
    assert os_section["target"] == "111"
    assert os_section["tfa_auth"] == "auth:athena-tfa"
    assert os_section["on_conflict"] == "no-delete"  # never prompts
    assert os_section["videos"] == "no"
    assert parser["auth:athena"]["type"] == CREDENTIALS_TYPE
    assert parser[parser.default_section]["check_for_updates"] == "no"


def test_build_config_without_totp(tmp_path):
    settings = make_settings(tmp_path, ilias_totp_secret=None)
    parser = build_config(settings, crawl_targets([semester()], tmp_path))
    assert "auth:athena-tfa" not in parser
    assert "tfa_auth" not in parser["crawl:ws25-os"]


async def test_pferd_loads_our_config_and_authenticators(tmp_path):
    settings = make_settings(tmp_path)
    targets = crawl_targets([semester()], tmp_path)
    register_authenticators(settings)
    assert {CREDENTIALS_TYPE, TOTP_TYPE} <= AUTHENTICATORS.keys()

    pferd = Pferd(Config(build_config(settings, targets)), None, None)
    pferd._load_authenticators()  # what pferd.run() does first, without network access
    pferd._load_crawlers()
    assert set(pferd._crawlers) == {"crawl:ws25-os", "crawl:ws25-la"}
    assert await pferd._authenticators["auth:athena-tfa"].password() == pyotp.TOTP(SECRET).now()


def test_register_requires_credentials(tmp_path):
    with pytest.raises(RuntimeError, match="credentials missing"):
        register_authenticators(make_settings(tmp_path, ilias_password=None))


def test_relative_data_dir_is_not_nested(tmp_path, monkeypatch):
    """Regression: ATHENA_DATA_DIR=data ended up in data/data/<semester>/<module>."""
    monkeypatch.chdir(tmp_path)
    settings = make_settings(tmp_path, data_dir="data")
    targets = crawl_targets([semester()], settings.data_dir)
    parser = build_config(settings, targets)

    expected = tmp_path.resolve() / "data" / "ws25" / "os"
    assert targets[0].output_dir == expected
    assert parser["crawl:ws25-os"]["output_dir"] == str(expected)
    assert parser[parser.default_section]["working_dir"] == str(tmp_path.resolve() / "data")

    # what PFERD does: working_dir / output_dir
    pferd = Pferd(Config(parser), None, None)
    register_authenticators(settings)
    pferd._load_authenticators()
    pferd._load_crawlers()
    resolved = pferd._crawlers["crawl:ws25-os"]._output_dir._root
    assert resolved == expected
    # crawled pages are saved below the data dir (hidden), where exercises.py reads them
    dump_dir = pferd._crawlers["crawl:ws25-os"]._dump_dir
    assert dump_dir.parent.parent == tmp_path.resolve() / "data" / ".pferd-pages"
    assert dump_dir.parent.name == "ws25-os"


def test_stray_paths_after_switching_to_several_courses(tmp_path):
    from athena.ilias.crawl import stray_paths

    sem = Semester.model_validate(
        {
            "id": "ws25",
            "label": "WS25/26",
            "start": "2025-10-13",
            "end": "2026-02-13",
            "modules": [
                {
                    "id": "ti",
                    "name": "TI",
                    "ilias_ref": [{"ref": 1, "folder": "DT"}, {"ref": 2, "folder": "RO"}],
                },
                {"id": "os", "name": "OS", "ilias_ref": 3},
            ],
        }
    )
    ti = tmp_path / "ws25" / "ti"
    for folder in ["DT", "RO", "Vorlesung", ".hidden"]:
        (ti / folder).mkdir(parents=True)
    (ti / "Blatt01.pdf").write_bytes(b"old")
    (tmp_path / "ws25" / "os" / "Vorlesung").mkdir(parents=True)  # single course: fine

    assert stray_paths([sem], tmp_path) == ["ws25/ti/Blatt01.pdf", "ws25/ti/Vorlesung"]
