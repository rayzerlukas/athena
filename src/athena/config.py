from pathlib import Path

from pydantic import Field, SecretStr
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
    """Local timezone: for times in the semester files and ILIAS pages, and connector output."""

    open_sheet_max_age_days: int = Field(default=14, ge=0)
    """Sheets without an ILIAS deadline count as open for this many days after they appeared."""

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
