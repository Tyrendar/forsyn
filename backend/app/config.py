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
    # Host names the API answers to (DNS-rebinding protection); unsafe methods from a browser
    # are accepted only from origins on these hosts.
    allowed_hosts: list[str] = Field(
        ["127.0.0.1", "localhost", "::1"], alias="FORSYN_ALLOWED_HOSTS"
    )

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

    # LLM providers. Keys are read by env-var name (see app/llm/catalog.py) from the process
    # environment or .env; they stay in the backend and are never logged or returned.
    llm_free_only: bool = Field(True, alias="FORSYN_LLM_FREE_ONLY")
    # Paid models need BOTH llm_free_only=false AND the provider listed here.
    llm_paid_providers: list[str] = Field([], alias="FORSYN_LLM_PAID_PROVIDERS")
    llm_paid_daily_tokens: int = Field(200_000, ge=0, alias="FORSYN_LLM_PAID_DAILY_TOKENS")
    llm_prefer_free: bool = Field(True, alias="FORSYN_LLM_PREFER_FREE")
    llm_custom_providers: list[dict] = Field([], alias="FORSYN_LLM_CUSTOM_PROVIDERS")
    ollama_enabled: bool = Field(False, alias="OLLAMA_ENABLED")
    # How long a reachability probe result is trusted (re-check after toggling a VPN).
    llm_probe_ttl_s: int = Field(300, alias="FORSYN_LLM_PROBE_TTL_S")
    # Paper-trading monitor: refresh daily bars for active paper positions, simulate them and
    # raise alerts every N minutes (0 = only when triggered from the UI/API).
    paper_monitor_minutes: int = Field(60, ge=0, alias="FORSYN_PAPER_MONITOR_MINUTES")
    # Local Kronos forecast analyst (needs the optional `forecast` extra: torch etc.).
    forecast_enabled: bool = Field(True, alias="FORSYN_FORECAST_ENABLED")
    forecast_model: str = Field("NeoQuasar/Kronos-small", alias="FORSYN_FORECAST_MODEL")
    # Technical-analysis thresholds (JSON object; see app/analysis/config.py).
    technical_config: dict = Field({}, alias="FORSYN_TECHNICAL_CONFIG")


@lru_cache
def get_settings() -> Settings:
    return Settings()
