from pydantic_settings import SettingsConfigDict

from athena.common.config import BaseAppSettings
from athena.common.logging import configure_logging, get_logger


class DemoSettings(BaseAppSettings):
    model_config = SettingsConfigDict(env_prefix="DEMO_")

    name: str = "demo"


def test_settings_read_env(monkeypatch):
    monkeypatch.setenv("DEMO_NAME", "olymp")
    monkeypatch.setenv("DEMO_LOG_LEVEL", "DEBUG")
    settings = DemoSettings(_env_file=None)
    assert settings.name == "olymp"
    assert settings.log_level == "DEBUG"


def test_logging_configures():
    configure_logging("INFO", json=True)
    get_logger("test").info("hello")


def test_app_version(monkeypatch):
    from athena.common.version import app_version

    monkeypatch.delenv("APP_VERSION", raising=False)
    assert app_version() == "dev"
    monkeypatch.setenv("APP_VERSION", "1.2.3")
    assert app_version() == "1.2.3"


def test_load_reads_extra_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / "demo.env"
    env_file.write_text("DEMO_NAME=from-file\nDEMO_LOG_LEVEL=WARNING\n")
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("DEMO_ENV_FILE", str(env_file))
    monkeypatch.setenv("DEMO_LOG_LEVEL", "DEBUG")  # real env vars win over files
    settings = DemoSettings.load()
    assert settings.name == "from-file"
    assert settings.log_level == "DEBUG"


def test_http_client_loggers_stay_quiet(caplog):
    """httpx and httpcore log at WARNING, so request URLs with secrets never reach the log."""
    import logging

    configure_logging("DEBUG", json=True)
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        assert logger.level == logging.WARNING
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("httpx").info(
            "HTTP Request: POST https://api.telegram.org/bot123:SECRET/getMe"
        )
    assert "SECRET" not in caplog.text


def test_a_removed_setting_is_ignored(monkeypatch, tmp_path):
    """Settings of earlier versions may still be in the environment or the env file."""
    from athena.config import Settings

    monkeypatch.setenv("ATHENA_OPEN_SHEET_MAX_AGE_DAYS", "-1")
    env = tmp_path / "athena.env"
    env.write_text("ATHENA_OPEN_SHEET_MAX_AGE_DAYS=14\nATHENA_WEB_PORT=8123\n")
    assert Settings(_env_file=env).web_port == 8123
