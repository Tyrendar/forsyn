"""Application settings, loaded from environment variables and the repo-root .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    env: str = Field("development", alias="FORSYN_ENV")
    log_level: str = Field("INFO", alias="FORSYN_LOG_LEVEL")
    log_json: bool = Field(True, alias="FORSYN_LOG_JSON")
    # SecretStr keeps the password out of repr() and accidental logging.
    database_url: SecretStr = Field(
        SecretStr("postgresql+psycopg://forsyn:forsyn@127.0.0.1:5432/forsyn"),
        alias="DATABASE_URL",
    )
    api_host: str = Field("127.0.0.1", alias="FORSYN_API_HOST")
    api_port: int = Field(8000, alias="FORSYN_API_PORT")
    cors_origins: list[str] = Field(["http://localhost:5173"], alias="FORSYN_CORS_ORIGINS")

    # Market data. Enabled crypto venues (codes from app.marketdata.registry.VENUES).
    crypto_venues: list[str] = Field(["kucoin", "kucoin-futures"], alias="FORSYN_CRYPTO_VENUES")
    # Optional outbound proxy for market-data requests: http://host:port or socks5://host:port.
    marketdata_proxy: SecretStr | None = Field(None, alias="FORSYN_MARKETDATA_PROXY")
    # Iranian markets (TSETMC, Codal). Separate proxy: these sites may need *no* VPN.
    iran_markets: bool = Field(True, alias="FORSYN_IRAN_MARKETS")
    iran_proxy: SecretStr | None = Field(None, alias="FORSYN_IRAN_PROXY")
    # Yahoo Finance (unofficial, keyless): international stocks/ETFs, FX, metal futures.
    yahoo: bool = Field(True, alias="FORSYN_YAHOO")
    yahoo_symbols: list[str] | None = Field(None, alias="FORSYN_YAHOO_SYMBOLS")


@lru_cache
def get_settings() -> Settings:
    return Settings()
