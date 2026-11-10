"""Base settings that every olymp app extends.

Values come from environment variables or a local `.env` file. Each app
defines its own subclass with an `env_prefix` (e.g. `APOLLO_`).
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseAppSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    log_level: str = "INFO"
    log_json: bool = True
    """JSON logs in containers; set to false locally for readable console output."""

    healthcheck_url: str | None = None
    """Optional ping URL (e.g. healthchecks.io) to signal the app is alive."""
