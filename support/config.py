from functools import lru_cache
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    commerce_url: str = "sqlite+aiosqlite:///file:_DB/ecommerce.db?mode=ro&uri=true"
    state_url: str = "sqlite+aiosqlite:///support.runtime.db"
    tool_url: str = "http://127.0.0.1:8001"
    jwt_secret: SecretStr
    tool_secret: SecretStr
    jwt_issuer: str = "customer-support"
    jwt_audience: str = "customer-support-api"
    knowledge_path: str = "_KB"
    shop_name: str = "the store"
    requests_per_minute: int = Field(default=60, ge=1, le=10000)


@lru_cache
def settings() -> Settings:
    config = Settings()
    for secret in (config.jwt_secret, config.tool_secret):
        if len(secret.get_secret_value()) < 32:
            raise ValueError("Configure secrets with at least 32 characters")
    return config
