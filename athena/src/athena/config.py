from pathlib import Path

from olymp_shared.config import BaseAppSettings
from pydantic_settings import SettingsConfigDict


class Settings(BaseAppSettings):
    # Merged with the base config by pydantic; only the prefix changes.
    model_config = SettingsConfigDict(env_prefix="ATHENA_")

    database_url: str = "postgresql+asyncpg://athena:athena@localhost:5432/athena"
    semesters_dir: Path = Path("/config/semesters")
    """Directory with semester definitions (`*.yaml`, files starting with `_` are ignored)."""

    timezone: str = "Europe/Berlin"
    """Timezone used to interpret times in the semester YAML files."""
