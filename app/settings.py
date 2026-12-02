from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    public_base_url: str = ""
    service_api_key: SecretStr = SecretStr("")
    searchapi_io_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    default_provider: Literal["tavily", "searchapi", "searchapi_google"] = "tavily"
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def settings() -> Settings:
    return Settings()

