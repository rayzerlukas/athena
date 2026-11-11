"""Base settings for athena's `Settings` (formerly shared by all olymp apps).

Values come from environment variables, a local `.env` file and, on the
server, an optional env file named by `<PREFIX>ENV_FILE` (e.g.
`ATHENA_ENV_FILE=/data/config/athena.env`). Real environment variables win
over files. Empty values (`KEY=`) count as not set. Each app defines its own
subclass with an `env_prefix`.
"""

import os
from pathlib import Path
from typing import Self

from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseAppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # `KEY=` (as in .env.example) means "not set", not an empty string.
        env_ignore_empty=True,
    )

    log_level: str = "INFO"
    log_json: bool = True
    """JSON logs in containers; set to false locally for readable console output."""

    healthcheck_url: str | None = None
    """Optional ping URL (e.g. healthchecks.io) to signal the app is alive."""

    @classmethod
    def load(cls) -> Self:
        """Instantiate settings, also reading the env file named by `<PREFIX>ENV_FILE`."""
        prefix = cls.model_config.get("env_prefix", "")
        extra = os.environ.get(f"{prefix}ENV_FILE")
        files: tuple[Path, ...] = (Path(".env"),) + ((Path(extra),) if extra else ())
        # `_env_file` is a pydantic-settings init argument missing from the synthesized signature
        return cls(_env_file=files)  # pyright: ignore[reportCallIssue]
