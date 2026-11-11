import datetime as dt
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from athena.common.config import BaseAppSettings


class Settings(BaseAppSettings):
    # Merged with the base config by pydantic; only the prefix changes.
    model_config = SettingsConfigDict(env_prefix="ATHENA_")

    database_url: str = "postgresql+asyncpg://athena:athena@localhost:5432/athena"
    semesters_dir: Path = Path("/config/semesters")
    """Directory with semester definitions (`*.yaml`, files starting with `_` are ignored)."""

    data_dir: Path = Path("/data/files")
    """Where downloaded documents are stored."""

    timezone: str = "Europe/Berlin"
    """Timezone used to interpret times in the semester YAML files."""

    open_sheet_max_age_days: int = 14
    """Sheets without a known deadline count as open for this many days after they appeared."""

    # --- ILIAS (KIT) ---
    ilias_username: str | None = None
    """KIT account, e.g. "uxxxx"."""
    ilias_password: SecretStr | None = None
    ilias_totp_secret: SecretStr | None = None
    """Base32 secret of an authenticator (TOTP) token, not a 6-digit code."""
    crawl_interval_minutes: int = 180
    """How often the worker crawls ILIAS. 0 disables crawling in `run`."""
    crawl_videos: bool = False
    """Also download lecture videos (large!)."""

    @property
    def ilias_configured(self) -> bool:
        return bool(self.ilias_username and self.ilias_password)

    # --- MCP connector (see docs/athena/connector.md) ---
    mcp_token: SecretStr | None = None
    """Bearer token Claude must send. Required unless the server only listens on localhost."""
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8080
    mcp_max_pages: int = 20
    """Maximum pages returned by one read_document call."""

    # --- status page (see docs/athena/status-page.md) ---
    status_host: str = "127.0.0.1"
    """Address of the status page. No authentication: never expose it publicly."""
    status_port: int = 8081

    # --- Telegram bot (see docs/athena/telegram.md) ---
    telegram_bot_token: SecretStr | None = None
    """Token from @BotFather."""
    telegram_chat_id: int | None = None
    """The only chat the bot answers and writes to. Unset: /start replies with your id."""
    telegram_daily_time: dt.time = dt.time(7, 30)
    """Local time of the daily /offen message."""
    telegram_api_url: str = "https://api.telegram.org"
    """Bot API server. Only changed for tests (fake Telegram) or a self-hosted Bot API."""

    @property
    def telegram_base_url(self) -> str:
        return self.telegram_api_url.rstrip("/") + "/bot"

    @property
    def telegram_base_file_url(self) -> str:
        return self.telegram_api_url.rstrip("/") + "/file/bot"

    @property
    def telegram_configured(self) -> bool:
        return self.telegram_bot_token is not None and self.telegram_chat_id is not None
