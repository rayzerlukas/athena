"""`athena.env_file`: read and write the env file the web app manages (#87)."""

import stat

import pytest
from dotenv import dotenv_values

from athena import env_file
from athena.config import Settings
from athena.env_file import EnvFileError


class AnyKey:
    """`allowed=` for tests that write arbitrary keys."""

    def __contains__(self, _key: object) -> bool:
        return True


def write(changes, file=None) -> None:
    env_file.update(changes, file, allowed=AnyKey())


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
    write({"ATHENA_ILIAS_PASSWORD": value}, file)
    assert dotenv_values(file)["ATHENA_ILIAS_PASSWORD"] == value
    assert env_file.read(file)["ATHENA_ILIAS_PASSWORD"] == value


def test_settings_read_written_values(tmp_path, monkeypatch):
    file = tmp_path / "athena.env"
    monkeypatch.setenv("ATHENA_ENV_FILE", str(file))
    monkeypatch.delenv("ATHENA_ILIAS_PASSWORD", raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    write({"ATHENA_ILIAS_PASSWORD": "$x 'y' #z", "ATHENA_CRAWL_VIDEOS": "true"})
    settings = Settings.load()
    assert settings.ilias_password is not None
    assert settings.ilias_password.get_secret_value() == "$x 'y' #z"
    assert settings.crawl_videos is True


def test_update_keeps_other_lines(tmp_path):
    file = tmp_path / "athena.env"
    file.write_text(ORIGINAL)
    file.chmod(0o644)
    write(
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
    write({"A": "1", "B": "2"}, file)
    assert mode(file) == 0o600
    write({"A": None}, file)
    assert file.read_text() == "B='2'\n"
    assert env_file.read(file) == {"B": "2"}


def test_appends_after_a_last_line_without_newline(tmp_path):
    file = tmp_path / "athena.env"
    file.write_text("# no newline\nA=1")
    write({"B": "2"}, file)
    assert file.read_text() == "# no newline\nA=1\nB='2'\n"
    write({"A": "3"}, file)
    assert file.read_text() == "# no newline\nA='3'\nB='2'\n"


def test_crlf_lines_keep_their_ending(tmp_path):
    file = tmp_path / "athena.env"
    file.write_bytes(b"A=1\r\nB=2\r\n")
    write({"A": "x"}, file)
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
            write(changes, file)
    assert file.read_text() == "A=1\n"  # untouched


def test_without_env_file(monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE", raising=False)
    assert env_file.path() is None
    assert env_file.read() == {}
    with pytest.raises(EnvFileError, match="ATHENA_ENV_FILE is not set"):
        write({"A": "1"})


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
    with pytest.raises(EnvFileError, match=r"can.t write .*uid 1000"):
        write({"A": "2"}, file)
    assert file.read_text() == "A=1\n"
    assert [p.name for p in tmp_path.iterdir()] == ["athena.env"]


def test_only_allowed_keys_are_written(tmp_path):
    file = tmp_path / "athena.env"
    env_file.update({"ATHENA_CRAWL_VIDEOS": "true"}, file, allowed={"ATHENA_CRAWL_VIDEOS"})
    with pytest.raises(EnvFileError, match="can't be written"):
        env_file.update({"ATHENA_DATABASE_URL": "x"}, file, allowed={"ATHENA_CRAWL_VIDEOS"})
    assert file.read_text() == "ATHENA_CRAWL_VIDEOS='true'\n"


def test_symlink_target_is_updated(tmp_path):
    """A symlinked env file (e.g. into a secrets directory) stays a symlink."""
    target = tmp_path / "secrets" / "athena.env"
    target.parent.mkdir()
    target.write_text("# keep\nA=1\n")
    link = tmp_path / "athena.env"
    link.symlink_to(target)
    write({"A": "2"}, link)
    assert link.is_symlink()
    assert target.read_text() == "# keep\nA='2'\n"
    assert mode(target) == 0o600
    assert sorted(p.name for p in target.parent.iterdir()) == ["athena.env"]


def test_read_only_directory_gives_a_plain_error(tmp_path):
    import os

    if os.geteuid() == 0:
        pytest.skip("root can write to read-only directories")
    config = tmp_path / "config"
    config.mkdir()
    config.chmod(0o555)
    try:
        with pytest.raises(EnvFileError, match="must be writable"):
            write({"A": "1"}, config / "athena.env")
    finally:
        config.chmod(0o755)
