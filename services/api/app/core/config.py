"""Validated application settings.

Settings are read from environment variables (and an optional ``.env`` file in the service
directory). Validation fails closed: unsafe combinations stop the application from starting.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.domain.currency import get_crypto_asset, get_fiat_currency

APP_VERSION: Final = "0.1.0"
CURRENT_PHASE: Final = "PHASE_01"

#: Hosts the Binance adapter may contact. Prevents a mis-set base URL from sending traffic
#: (or, in future phases, credentials) to an arbitrary host.
BINANCE_ALLOWED_HOSTS: Final = frozenset(
    {
        "www.binance.com",
        "api.binance.com",
        "api-gcp.binance.com",
        "api1.binance.com",
        "api2.binance.com",
        "api3.binance.com",
        "api4.binance.com",
    }
)


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class ProviderName(StrEnum):
    MOCK = "mock"
    BINANCE = "binance"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ------------------------------------------------------------------
    app_name: str = "Wilsoft Quant"
    app_env: Environment = Environment.DEVELOPMENT
    app_debug: bool = False
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_timezone: str = "Africa/Kampala"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    api_prefix: str = "/api/v1"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    openapi_enabled: bool | None = None  # default: enabled outside production
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=1, le=100_000)
    #: Required in production until authentication exists (Phase 10).
    private_deployment_acknowledged: bool = False

    # --- Database ---------------------------------------------------------------------
    database_url: SecretStr | None = None
    direct_database_url: SecretStr | None = None
    database_connect_timeout_seconds: int = Field(default=10, ge=1, le=120)
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_max_overflow: int = Field(default=5, ge=0, le=50)

    # --- Market data ------------------------------------------------------------------
    market_data_provider: ProviderName = ProviderName.MOCK
    mock_data_enabled: bool = False
    default_asset: str = "USDT"
    default_fiat: str = "UGX"
    provider_request_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    provider_health_cache_seconds: int = Field(default=60, ge=5, le=3600)
    market_data_max_age_seconds: int = Field(default=60, ge=1, le=3600)

    binance_enabled: bool = False
    binance_public_base_url: str = "https://www.binance.com"
    # Reserved: signed SAPI endpoints are not used in Phase 01.
    binance_sapi_base_url: str = "https://api.binance.com"
    binance_api_key: SecretStr | None = None
    binance_api_secret: SecretStr | None = None

    # --- Financial mutation switches (must stay false in Phase 01) -----------------
    live_trading_enabled: bool = False
    withdrawals_enabled: bool = False
    payment_automation_enabled: bool = False

    # --- Reserved for future phases (inactive) ----------------------------------------
    telegram_alerts_enabled: bool = False
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    coingecko_enabled: bool = False
    coingecko_api_key: SecretStr | None = None
    ai_enabled: bool = False
    ai_provider: str = "ollama"
    ai_model: str | None = None
    ollama_base_url: str = "http://localhost:11434"
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    google_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None

    # ------------------------------------------------------------------------------------
    @field_validator(
        "database_url",
        "direct_database_url",
        "binance_api_key",
        "binance_api_secret",
        "telegram_bot_token",
        "coingecko_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "google_api_key",
        "groq_api_key",
        mode="before",
    )
    @classmethod
    def _blank_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("telegram_chat_id", "ai_model", "openapi_enabled", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                import json

                parsed = json.loads(text)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ALLOWED_ORIGINS must be a JSON list or CSV")
                return parsed
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def _validate_origins(cls, value: list[str]) -> list[str]:
        for origin in value:
            if origin == "*":
                raise ValueError("Wildcard CORS origins are not allowed")
            parts = urlsplit(origin)
            if parts.scheme not in {"http", "https"} or not parts.netloc or parts.path:
                raise ValueError(f"Invalid CORS origin {origin!r}: use scheme://host[:port]")
        return value

    @field_validator("api_prefix")
    @classmethod
    def _validate_prefix(cls, value: str) -> str:
        if not value.startswith("/") or value.endswith("/"):
            raise ValueError("API_PREFIX must start with '/' and not end with '/'")
        return value

    @field_validator("default_asset")
    @classmethod
    def _validate_asset(cls, value: str) -> str:
        return get_crypto_asset(value).code

    @field_validator("default_fiat")
    @classmethod
    def _validate_fiat(cls, value: str) -> str:
        return get_fiat_currency(value).code

    @field_validator("app_timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown timezone {value!r}") from exc
        return value

    @field_validator("binance_public_base_url", "binance_sapi_base_url")
    @classmethod
    def _validate_binance_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.hostname not in BINANCE_ALLOWED_HOSTS:
            raise ValueError("Binance base URLs must be https and on an allow-listed Binance host")
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("Binance base URLs must not contain a path, query or fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _validate_safety(self) -> Settings:
        errors: list[str] = []

        # Phase 01 is strictly read-only: financial mutation can never be switched on.
        for flag in ("live_trading_enabled", "withdrawals_enabled", "payment_automation_enabled"):
            if getattr(self, flag):
                errors.append(
                    f"{flag.upper()}=true is not supported: Phase 01 is read-only and has "
                    "no financial mutation capability."
                )

        if self.market_data_provider is ProviderName.MOCK and not self.mock_data_enabled:
            errors.append(
                "MARKET_DATA_PROVIDER=mock requires MOCK_DATA_ENABLED=true (mock mode must be "
                "enabled explicitly)."
            )
        if self.market_data_provider is ProviderName.BINANCE and not self.binance_enabled:
            errors.append("MARKET_DATA_PROVIDER=binance requires BINANCE_ENABLED=true.")

        if self.app_env is Environment.PRODUCTION:
            if self.mock_data_enabled or self.market_data_provider is ProviderName.MOCK:
                errors.append("Mock market data is not allowed in production.")
            if self.app_debug:
                errors.append("APP_DEBUG must be false in production.")
            if self.database_url is None:
                errors.append("DATABASE_URL is required in production.")
            if not self.private_deployment_acknowledged:
                errors.append(
                    "Authentication is not implemented yet. Production requires "
                    "PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true, confirming the service is only "
                    "reachable from a protected private network."
                )
            if any(o.startswith("http://") for o in self.cors_allowed_origins):
                errors.append("Production CORS origins must use https.")

        if errors:
            raise ValueError("Unsafe configuration:\n- " + "\n- ".join(errors))
        return self

    # ------------------------------------------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.PRODUCTION

    @property
    def docs_enabled(self) -> bool:
        if self.openapi_enabled is not None:
            return self.openapi_enabled
        return not self.is_production

    @property
    def database_required(self) -> bool:
        """The database is a mandatory dependency in production or whenever configured."""

        return self.is_production or self.database_url is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
