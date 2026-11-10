from olymp_shared.config import BaseAppSettings
from olymp_shared.logging import configure_logging, get_logger
from pydantic_settings import SettingsConfigDict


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
