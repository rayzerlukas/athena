"""`athena.env_file`: read and write the env file the web app manages (#87)."""

import stat

import pytest
from dotenv import dotenv_values

from athena import env_file
from athena.config import Settings
from athena.env_file import EnvFileError

TRICKY = [
    "plain",
    "with space",
    "p@ss#word",
    "$HOME $(id) $ {x} $",
    'it\'s "quoted"',
    "back\\slash\\\\double\\'",
    "trailing\\",
    " leading and trailing ",
    "=equals=",
    "ünïcödé",
    "",
]

ORIGINAL = """# athena secrets
ATHENA_ILIAS_USERNAME=uold   # inline comment

export ATHENA_LOG_LEVEL=DEBUG
UNKNOWN_KEY="keep me"
not a valid line
ATHENA_ILIAS_PASSWORD='old'
ATHENA_ILIAS_PASSWORD=duplicate
"""


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("value", TRICKY)
def test_values_round_trip_through_dotenv(tmp_path, value):
    """Whatever we write, python-dotenv (and so pydantic-settings) reads back unchanged."""
    file = tmp_path / "athena.env"
    env_file.update({"ATHENA_ILIAS_PASSWORD": value}, file)
    assert dotenv_values(file)["ATHENA_ILIAS_PASSWORD"] == value
    assert env_file.read(file)["ATHENA_ILIAS_PASSWORD"] == value


def test_settings_read_written_values(tmp_path, monkeypatch):
    file = tmp_path / "athena.env"
    monkeypatch.setenv("ATHENA_ENV_FILE", str(file))
    monkeypatch.delenv("ATHENA_ILIAS_PASSWORD", raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    env_file.update({"ATHENA_ILIAS_PASSWORD": "$x 'y' #z", "ATHENA_CRAWL_VIDEOS": "true"})
    settings = Settings.load()
    assert settings.ilias_password is not None
    assert settings.ilias_password.get_secret_value() == "$x 'y' #z"
    assert settings.crawl_videos is True


def test_update_keeps_other_lines(tmp_path):
    file = tmp_path / "athena.env"
    file.write_text(ORIGINAL)
    file.chmod(0o644)
    env_file.update(
        {
            "ATHENA_ILIAS_USERNAME": "unew",
            "ATHENA_ILIAS_PASSWORD": "new",
            "ATHENA_MCP_TOKEN": "tok",
            "ATHENA_ILIAS_TOTP_SECRET": None,  # not in the file: nothing to remove
        },
        file,
    )
    assert file.read_text() == (
        "# athena secrets\n"
        "ATHENA_ILIAS_USERNAME='unew'\n"
        "\n"
        "export ATHENA_LOG_LEVEL=DEBUG\n"
        'UNKNOWN_KEY="keep me"\n'
        "not a valid line\n"
        "ATHENA_ILIAS_PASSWORD='new'\n"
        "ATHENA_MCP_TOKEN='tok'\n"
    )
    assert mode(file) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["athena.env"]  # no temporary file left


def test_remove_and_create(tmp_path):
    file = tmp_path / "config" / "athena.env"
    env_file.update({"A": "1", "B": "2"}, file)
    assert mode(file) == 0o600
    env_file.update({"A": None}, file)
    assert file.read_text() == "B='2'\n"
    assert env_file.read(file) == {"B": "2"}


def test_appends_after_a_last_line_without_newline(tmp_path):
    file = tmp_path / "athena.env"
    file.write_text("# no newline\nA=1")
    env_file.update({"B": "2"}, file)
    assert file.read_text() == "# no newline\nA=1\nB='2'\n"
    env_file.update({"A": "3"}, file)
    assert file.read_text() == "# no newline\nA='3'\nB='2'\n"


def test_crlf_lines_keep_their_ending(tmp_path):
    file = tmp_path / "athena.env"
    file.write_bytes(b"A=1\r\nB=2\r\n")
    env_file.update({"A": "x"}, file)
    assert file.read_bytes() == b"A='x'\r\nB=2\r\n"


def test_invalid_keys_and_values_are_refused(tmp_path):
    file = tmp_path / "athena.env"
    file.write_text("A=1\n")
    for changes in (
        {"BAD KEY": "x"},
        {"1A": "x"},
        {"A": "two\nlines"},
        {"A": "cr\r"},
        {"A": "pa${HOME}ss"},  # python-dotenv would expand it, even in single quotes
    ):
        with pytest.raises(EnvFileError):
            env_file.update(changes, file)
    assert file.read_text() == "A=1\n"  # untouched


def test_without_env_file(monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE", raising=False)
    assert env_file.path() is None
    assert env_file.read() == {}
    with pytest.raises(EnvFileError, match="ATHENA_ENV_FILE is not set"):
        env_file.update({"A": "1"})


def test_read_uses_the_configured_file_and_tightens_its_mode(tmp_path, monkeypatch):
    file = tmp_path / "athena.env"
    monkeypatch.setenv("ATHENA_ENV_FILE", str(file))
    assert env_file.read() == {}  # missing file
    file.write_text("A=1\nB=\nNO_VALUE\n")
    file.chmod(0o644)
    assert env_file.read() == {"A": "1", "B": ""}
    assert mode(file) == 0o600


def test_failed_write_leaves_the_file_and_no_temporary(tmp_path, monkeypatch):
    file = tmp_path / "athena.env"
    file.write_text("A=1\n")

    def broken_replace(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(env_file.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        env_file.update({"A": "2"}, file)
    assert file.read_text() == "A=1\n"
    assert [p.name for p in tmp_path.iterdir()] == ["athena.env"]
