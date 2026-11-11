from olymp_shared.config import BaseAppSettings
from pydantic_settings import SettingsConfigDict


class Settings(BaseAppSettings):
    # Merged with the base config by pydantic; only the prefix changes.
    model_config = SettingsConfigDict(env_prefix="APOLLO_")
