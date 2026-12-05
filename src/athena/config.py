from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from athena.common.config import BaseAppSettings


class Settings(BaseAppSettings):
    # Merged with the base config by pydantic; only the prefix changes.
    model_config = SettingsConfigDict(env_prefix="ATHENA_")

    database_url: str = "postgresql+asyncpg://athena:athena@localhost:5432/athena"
    data_dir: Path = Path("/data/files")
    """Where downloaded documents are stored."""

    timezone: str = "Europe/Berlin"
    """Local timezone: for dates on ILIAS pages ("Heute, 23:59") and times in connector output."""

    open_sheet_max_age_days: int = Field(default=14, ge=0)
    """Sheets without an ILIAS deadline count as open for this many days after they appeared."""

    # --- ILIAS (KIT) ---
    ilias_username: str | None = None
    """KIT account, e.g. "uxxxx"."""
    ilias_password: SecretStr | None = None
    ilias_totp_secret: SecretStr | None = None
    """Base32 secret of an authenticator (TOTP) token, not a 6-digit code."""
    ilias_url: str = "https://ilias.studium.kit.edu"
    """ILIAS the login test (`test_login` job) talks to. Only changed for tests against a
    fake ILIAS; crawls always use KIT's ILIAS (PFERD's `kit-ilias-web` crawler)."""
    crawl_interval_minutes: int = 180
    """How often the worker crawls ILIAS. 0 disables crawling in `run`."""
    crawl_videos: bool = False
    """Also download lecture videos (large!)."""

    @property
    def ilias_configured(self) -> bool:
        return bool(self.ilias_username and self.ilias_password)

    # --- web process: web app at /, connector at /mcp (docs/athena/connector.md) ---
    web_host: str = "127.0.0.1"
    """Listen address of `athena web`."""
    web_port: int = 8080
    mcp_token: SecretStr | None = None
    """Bearer token Claude must send for /mcp. Without one, `athena web` starts but refuses
    every /mcp request; the web app generates one (page Connector)."""
    mcp_max_pages: int = 20
    """Maximum pages returned by one read_document call."""
