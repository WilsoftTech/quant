"""Validated application settings.

Settings are read from environment variables (and an optional ``.env`` file in the service
directory). Validation fails closed: unsafe combinations stop the application from starting.
"""

from __future__ import annotations

import json
import re
from datetime import time
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.domain.currency import get_crypto_asset, get_fiat_currency

APP_VERSION: Final = "0.6.0"
CURRENT_PHASE: Final = "PHASE_09"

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


#: Payment-method identifiers accepted in INGESTION_PAYMENT_METHODS (provider identifiers such
#: as ``MTNMobileMoney``; letters, digits, ``_`` and ``-`` only).
_PAYMENT_METHOD_ID: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
#: Telegram chat ids: a (possibly negative) integer, or a public @channelusername.
_TELEGRAM_CHAT_ID: Final = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$")
#: Minimum length of the advertiser pseudonymization key (HMAC-SHA256).
PSEUDONYM_KEY_MIN_LENGTH: Final = 32


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class ProviderName(StrEnum):
    MOCK = "mock"
    BINANCE = "binance"


class AIProviderName(StrEnum):
    """Where AI prompts are sent. Ollama runs on the operator's host or network; OpenAI is a
    cloud service and is used only when chosen explicitly (docs/decisions/0020)."""

    OLLAMA = "ollama"
    OPENAI = "openai"


def is_private_host(host: str | None) -> bool:
    """Loopback, private-network or link-local address, or ``localhost``."""

    import ipaddress

    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # A validation error must never echo the configured values: they include secrets.
        hide_input_in_errors=True,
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
    #: Signed, read-only account history (Phase 07, docs/decisions/0018). Used by the operator
    #: CLI only; the API process never signs a request.
    binance_sapi_base_url: str = "https://api.binance.com"
    binance_api_key: SecretStr | None = None
    binance_api_secret: SecretStr | None = None
    #: Off by default. On, the ledger CLI may fetch C2C order history with the key above, after
    #: checking that the key can read only and is IP-restricted.
    binance_account_history_enabled: bool = False
    #: recvWindow of signed requests (documented default 5000 ms, maximum 60000 ms).
    binance_recv_window_ms: int = Field(default=5000, ge=1000, le=60_000)

    # --- Market-data ingestion (Phase 02) -------------------------------------------------
    #: Off by default: continuous polling keeps a serverless database awake (cost).
    ingestion_enabled: bool = False
    #: Each (direction, payment method) query runs at most once per interval (>= 30 s).
    ingestion_interval_seconds: int = Field(default=60, ge=30, le=3600)
    ingestion_payment_methods: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["MTNMobileMoney", "airtelmoney", "BANK"]
    )
    ingestion_ads_per_query: int = Field(default=20, ge=1, le=20)
    #: Pause between consecutive provider requests inside one cycle (no bursts).
    ingestion_request_spacing_seconds: float = Field(default=2.0, ge=0.5, le=30)
    #: Upper bound of the exponential backoff after failed or rate-limited cycles.
    ingestion_max_backoff_seconds: int = Field(default=900, ge=60, le=21_600)
    #: 0 writes every cycle. A larger value buffers snapshots in memory and writes them in
    #: batches, letting a serverless database (Neon) scale to zero between writes.
    ingestion_flush_interval_seconds: int = Field(default=0, ge=0, le=3600)
    #: Live snapshots older than this are STALE. Default: three polling intervals.
    ingestion_stale_after_seconds: int | None = Field(default=None, ge=30, le=86_400)
    #: Consecutive fully failed cycles before a PROVIDER_UNAVAILABLE alert opens.
    ingestion_alert_failure_threshold: int = Field(default=3, ge=1, le=100)
    #: HMAC key that turns advertiser nicknames into stable pseudonyms. Nicknames are never
    #: stored. Required when ingestion is enabled. Changing it breaks pseudonym continuity.
    advertiser_pseudonym_key: SecretStr | None = None

    # --- Retention (Phase 02) -------------------------------------------------------------
    advertisement_retention_days: int = Field(default=7, ge=1, le=90)
    market_summary_retention_days: int = Field(default=90, ge=1, le=730)
    health_check_retention_days: int = Field(default=30, ge=1, le=365)
    alert_retention_days: int = Field(default=90, ge=1, le=730)

    # --- Arbitrage and profitability engine (Phase 03) -------------------------------------
    #: A gated cycle is an opportunity only above this projected net profit and return.
    opportunity_min_net_profit: Decimal = Field(default=Decimal(0), ge=0)
    opportunity_min_net_return_ratio: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Cycles whose weaker counterparty scores below this (0..1) are ignored. 0: no filter.
    opportunity_min_counterparty_score: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Open opportunities tracked per (buy rail, sell rail) combination.
    opportunity_max_per_rail_pair: int = Field(default=5, ge=1, le=20)
    opportunity_retention_days: int = Field(default=90, ge=1, le=730)

    # --- Financial mutation switches (must stay false) ------------------------------
    live_trading_enabled: bool = False
    withdrawals_enabled: bool = False
    payment_automation_enabled: bool = False

    # --- Telegram alerts (Phase 05, docs/decisions/0015) ----------------------------------
    #: Off by default. On, it needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
    telegram_alerts_enabled: bool = False
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    telegram_request_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    #: Operator cap on messages an hour. CRITICAL provider alerts and the digest are exempt.
    telegram_max_messages_per_hour: int = Field(default=20, ge=1, le=1200)
    #: Alert rules. Only net-profitable opportunities (costs verified) can ever be announced.
    alert_opportunity_alerts_enabled: bool = True
    alert_provider_alerts_enabled: bool = True
    #: Announce an opportunity only when a second evaluation confirms it (ACTIVE).
    alert_require_confirmation: bool = True
    alert_min_net_return_ratio: Decimal = Field(default=Decimal(0), ge=0, le=1)
    alert_min_net_profit: Decimal = Field(default=Decimal(0), ge=0)
    #: Minimum fiat paid on the buy leg.
    alert_min_size: Decimal = Field(default=Decimal(0), ge=0)
    alert_min_merchant_score: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Payment rails both legs must use (comma-separated). Empty: every rail.
    alert_rails: Annotated[list[str], NoDecode] = Field(default_factory=list)
    #: Local time (APP_TIMEZONE), HH:MM. Opportunity alerts are not sent in this window.
    alert_quiet_hours_start: time | None = None
    alert_quiet_hours_end: time | None = None
    alert_daily_digest_enabled: bool = False
    #: Local hour (0-23) at or after which the daily digest goes out.
    alert_daily_digest_hour: int = Field(default=8, ge=0, le=23)
    notification_retention_days: int = Field(default=90, ge=1, le=730)

    # --- Paper trading and backtesting (Phase 06, docs/decisions/0016, 0017) -------------
    #: Off by default. On, a stored strategy runs forward on every ingestion cycle and records
    #: simulated (PAPER) trades. It never places an order.
    paper_trading_enabled: bool = False
    paper_strategy_key: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,79}$")
    #: Empty: the latest stored version.
    paper_strategy_version: int | None = Field(default=None, ge=1)
    paper_seed: int = Field(default=1, ge=0, le=2**62)
    #: TOML file with an [assumptions] table. Empty: the documented conservative defaults.
    paper_assumptions_file: str | None = None
    simulation_retention_days: int = Field(default=180, ge=1, le=730)

    # --- Ledger and reconciliation (Phase 07, docs/decisions/0018, 0019) ------------------
    #: Fernet keys (comma-separated, newest first) that encrypt personal fields of statement
    #: lines. Required to import statements. Older keys still decrypt (rotation).
    ledger_encryption_keys: SecretStr | None = None
    #: Encrypted personal fields are deleted this many days after they were stored. The ledger
    #: records themselves are kept: they are the books.
    ledger_personal_data_retention_days: int = Field(default=365, ge=30, le=3650)
    #: The ledger configuration (chart, reconciliation rules, statement sources). The API reads
    #: its [reconciliation] rules to report open items; without it, the documented defaults.
    ledger_config_file: str | None = None

    # --- AI market intelligence (Phase 08, docs/decisions/0020, 0021) ----------------------
    #: Kill switch. Off: no model is ever called, and every other feature works unchanged.
    ai_enabled: bool = False
    #: ollama (local, default) or openai (cloud: prompts leave the host).
    ai_provider: AIProviderName = AIProviderName.OLLAMA
    ai_model: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9._:/-]+$")
    #: Loopback or private-network address only: prompts must stay on the operator's network.
    ollama_base_url: str = "http://localhost:11434"
    openai_api_key: SecretStr | None = None
    ai_request_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    #: Upper bound on generated tokens per request (reasoning tokens included where reported).
    ai_max_output_tokens: int = Field(default=1200, ge=16, le=8000)
    #: Daily caps (operator time zone), counted from stored outputs so a restart keeps them.
    ai_max_requests_per_day: int = Field(default=50, ge=1, le=10_000)
    ai_max_tokens_per_day: int = Field(default=200_000, ge=1000, le=10_000_000)
    #: Market commentary every N hours on ingestion cycles. 0: only on demand (CLI).
    ai_commentary_interval_hours: int = Field(default=0, ge=0, le=168)
    #: Hours of history a commentary or answer is based on.
    ai_window_hours: int = Field(default=24, ge=1, le=168)
    ai_output_retention_days: int = Field(default=90, ge=1, le=730)
    #: Statistical anomaly detection (no model) after each completed hour, on ingestion cycles.
    anomaly_detection_enabled: bool = False
    anomaly_baseline_days: int = Field(default=7, ge=2, le=30)
    #: Robust score (median/MAD) at or above which an hour is anomalous.
    anomaly_threshold: Decimal = Field(default=Decimal("3.5"), ge=1, le=50)
    anomaly_retention_days: int = Field(default=90, ge=1, le=730)

    # --- Merchant ad management (Phase 09, docs/decisions/0022, 0023) ----------------------
    #: Off by default. On, the operator CLI (scripts.merchant) may propose and confirm ad
    #: actions on the operator's own merchant account. The API process never loads it.
    merchant_actions_enabled: bool = False
    #: On by default: the whole flow runs against reads and logs each write it would send.
    merchant_dry_run: bool = True
    #: Must also be true for any real write, and is honoured only once every live-send gate of
    #: ADR 0022 §9 is met (see ``app.providers.binance_merchant.client.LIVE_SEND_GATES_MET``).
    merchant_live_send_acknowledged: bool = False
    #: A dedicated key, separate from BINANCE_API_KEY: reading plus the ad-write permission
    #: only, IP-restricted, never withdrawal or transfer.
    binance_merchant_api_key: SecretStr | None = None
    binance_merchant_api_secret: SecretStr | None = None
    #: The permission flag Binance names for P2P ad writes. UNKNOWN until a real key shows it;
    #: empty, any flag beyond reading makes the key unsafe (fail closed).
    merchant_key_write_permission: str | None = Field(
        default=None, pattern=r"^(enable|permits)[A-Za-z]{2,60}$"
    )
    #: Binance advStatus numbers for Online and Offline. The Skill's files conflict (2 or 3 for
    #: Offline), so they are configured from the verified read check. Empty: every status reads
    #: as UNKNOWN and no action can proceed.
    merchant_status_online_code: int | None = Field(default=None, ge=0, le=99)
    merchant_status_offline_code: int | None = Field(default=None, ge=0, le=99)
    #: Guardrails (ADR 0022 §4), in basis points of the reference price.
    merchant_max_price_deviation_bps: Decimal = Field(default=Decimal(150), gt=0, le=500)
    merchant_max_undercut_bps: Decimal = Field(default=Decimal(25), ge=0, le=100)
    merchant_max_price_step_bps: Decimal = Field(default=Decimal(100), gt=0, le=300)
    #: Reprices that reach Binance per day (APP_TIMEZONE), and the minimum gap per ad.
    merchant_daily_action_cap: int = Field(default=10, ge=1, le=50)
    merchant_min_interval_seconds: int = Field(default=60, ge=30, le=3600)
    #: How long a proposal may be confirmed and executed.
    merchant_proposal_validity_seconds: int = Field(default=120, ge=30, le=300)
    merchant_request_timeout_seconds: float = Field(default=10.0, gt=0, le=30)

    # --- Reserved for future phases (inactive) ----------------------------------------
    coingecko_enabled: bool = False
    coingecko_api_key: SecretStr | None = None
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
        "advertiser_pseudonym_key",
        "ledger_encryption_keys",
        "binance_merchant_api_key",
        "binance_merchant_api_secret",
        mode="before",
    )
    @classmethod
    def _blank_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "telegram_chat_id",
        "alert_quiet_hours_start",
        "alert_quiet_hours_end",
        "ai_model",
        "openapi_enabled",
        "ingestion_stale_after_seconds",
        "paper_strategy_key",
        "paper_strategy_version",
        "paper_assumptions_file",
        "ledger_config_file",
        "merchant_key_write_permission",
        "merchant_status_online_code",
        "merchant_status_offline_code",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "cors_allowed_origins", "ingestion_payment_methods", "alert_rails", mode="before"
    )
    @classmethod
    def _parse_string_list(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                parsed = json.loads(text)
                if not isinstance(parsed, list):
                    raise ValueError("expected a JSON list or comma-separated values")
                return parsed
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @field_validator("ingestion_payment_methods")
    @classmethod
    def _validate_payment_methods(cls, value: list[str]) -> list[str]:
        if not 1 <= len(value) <= 10:
            raise ValueError("INGESTION_PAYMENT_METHODS needs between 1 and 10 identifiers")
        if len(set(value)) != len(value):
            raise ValueError("INGESTION_PAYMENT_METHODS contains duplicates")
        for identifier in value:
            if not _PAYMENT_METHOD_ID.fullmatch(identifier):
                raise ValueError(f"Invalid payment-method identifier {identifier!r}")
        return value

    @field_validator("alert_rails")
    @classmethod
    def _validate_alert_rails(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("ALERT_RAILS contains duplicates")
        for identifier in value:
            if not _PAYMENT_METHOD_ID.fullmatch(identifier):
                raise ValueError(f"Invalid payment-method identifier {identifier!r}")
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

    @field_validator("ollama_base_url")
    @classmethod
    def _validate_ollama_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("OLLAMA_BASE_URL must be an http(s) URL")
        if not is_private_host(parts.hostname):
            raise ValueError(
                "OLLAMA_BASE_URL must be a loopback or private-network address: prompts must "
                "not leave the operator's network (use AI_PROVIDER=openai for a cloud model)."
            )
        if parts.path not in {"", "/"} or parts.query or parts.fragment or parts.username:
            raise ValueError("OLLAMA_BASE_URL must not contain a path, query or credentials")
        return value.rstrip("/")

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

        # The platform is strictly read-only: financial mutation can never be switched on.
        for flag in ("live_trading_enabled", "withdrawals_enabled", "payment_automation_enabled"):
            if getattr(self, flag):
                errors.append(
                    f"{flag.upper()}=true is not supported: the platform is read-only and has "
                    "no financial mutation capability."
                )

        if self.ingestion_enabled:
            if self.database_url is None:
                errors.append("INGESTION_ENABLED=true requires DATABASE_URL (snapshot storage).")
            key = self.advertiser_pseudonym_key
            if key is None or len(key.get_secret_value()) < PSEUDONYM_KEY_MIN_LENGTH:
                errors.append(
                    "INGESTION_ENABLED=true requires ADVERTISER_PSEUDONYM_KEY with at least "
                    f"{PSEUDONYM_KEY_MIN_LENGTH} characters (advertiser nicknames are never "
                    "stored)."
                )
        if (
            self.ingestion_stale_after_seconds is not None
            and self.ingestion_stale_after_seconds < self.ingestion_interval_seconds
        ):
            errors.append("INGESTION_STALE_AFTER_SECONDS must be >= INGESTION_INTERVAL_SECONDS.")
        if self.advertisement_retention_days > self.market_summary_retention_days:
            errors.append(
                "ADVERTISEMENT_RETENTION_DAYS must not exceed MARKET_SUMMARY_RETENTION_DAYS "
                "(advertisement rows belong to market summaries)."
            )

        if self.telegram_alerts_enabled:
            if self.telegram_bot_token is None:
                errors.append("TELEGRAM_ALERTS_ENABLED=true requires TELEGRAM_BOT_TOKEN.")
            if self.telegram_chat_id is None:
                errors.append("TELEGRAM_ALERTS_ENABLED=true requires TELEGRAM_CHAT_ID.")
        if self.telegram_chat_id is not None and not _TELEGRAM_CHAT_ID.fullmatch(
            self.telegram_chat_id
        ):
            errors.append("TELEGRAM_CHAT_ID must be a numeric chat id or an @channelusername.")
        if self.paper_trading_enabled:
            if not self.ingestion_enabled:
                errors.append(
                    "PAPER_TRADING_ENABLED=true requires INGESTION_ENABLED=true (it runs on "
                    "incoming snapshots)."
                )
            if self.database_url is None:
                errors.append("PAPER_TRADING_ENABLED=true requires DATABASE_URL (paper ledger).")
            if self.paper_strategy_key is None:
                errors.append("PAPER_TRADING_ENABLED=true requires PAPER_STRATEGY_KEY.")
        if self.binance_account_history_enabled and (
            self.binance_api_key is None or self.binance_api_secret is None
        ):
            errors.append(
                "BINANCE_ACCOUNT_HISTORY_ENABLED=true requires BINANCE_API_KEY and "
                "BINANCE_API_SECRET (a read-only, IP-restricted key)."
            )
        if self.ledger_encryption_keys is not None:
            from app.core.protection import FieldProtectionError, parse_keys

            try:
                parse_keys(self.ledger_encryption_keys.get_secret_value())
            except FieldProtectionError as exc:
                errors.append(f"LEDGER_ENCRYPTION_KEYS: {exc}")
        if self.ai_enabled:
            if self.database_url is None:
                errors.append("AI_ENABLED=true requires DATABASE_URL (outputs and daily caps).")
            if self.ai_model is None:
                errors.append("AI_ENABLED=true requires AI_MODEL (no default model is assumed).")
            if self.ai_provider is AIProviderName.OPENAI and self.openai_api_key is None:
                errors.append("AI_PROVIDER=openai requires OPENAI_API_KEY.")
        if self.ai_provider is AIProviderName.OLLAMA and self.ai_model is not None:
            from app.providers.ai.ollama import is_cloud_model

            if is_cloud_model(self.ai_model):
                errors.append(
                    "AI_MODEL names an Ollama cloud model: the local server would forward the "
                    "prompts to Ollama's cloud. Use a local model."
                )
        if self.ai_commentary_interval_hours and not self.ingestion_enabled:
            errors.append(
                "AI_COMMENTARY_INTERVAL_HOURS requires INGESTION_ENABLED=true (it runs on "
                "ingestion cycles); use the AI CLI for commentary on demand."
            )
        if self.anomaly_detection_enabled:
            if not self.ingestion_enabled:
                errors.append(
                    "ANOMALY_DETECTION_ENABLED=true requires INGESTION_ENABLED=true (it runs on "
                    "ingestion cycles); use the AI CLI to detect over stored history."
                )
            if self.database_url is None:
                errors.append("ANOMALY_DETECTION_ENABLED=true requires DATABASE_URL.")
        errors.extend(self._merchant_problems())
        if (self.alert_quiet_hours_start is None) is not (self.alert_quiet_hours_end is None):
            errors.append("ALERT_QUIET_HOURS_START and ALERT_QUIET_HOURS_END go together.")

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

    def _merchant_problems(self) -> list[str]:
        """Phase 09 (ADR 0022): ad actions are opt-in, never with mock data or in tests."""

        from app.domain.merchant_actions import FORBIDDEN_KEY_FLAGS

        errors: list[str] = []
        online, offline = self.merchant_status_online_code, self.merchant_status_offline_code
        if (online is None) is not (offline is None):
            errors.append(
                "MERCHANT_STATUS_ONLINE_CODE and MERCHANT_STATUS_OFFLINE_CODE go together."
            )
        elif online is not None and online == offline:
            errors.append("MERCHANT_STATUS_ONLINE_CODE and _OFFLINE_CODE must differ.")
        if self.merchant_key_write_permission in FORBIDDEN_KEY_FLAGS:
            errors.append(
                "MERCHANT_KEY_WRITE_PERMISSION names a withdrawal, transfer or trading "
                "permission: the merchant key must never hold it."
            )
        if self.merchant_actions_enabled:
            if self.binance_merchant_api_key is None or self.binance_merchant_api_secret is None:
                errors.append(
                    "MERCHANT_ACTIONS_ENABLED=true requires BINANCE_MERCHANT_API_KEY and "
                    "BINANCE_MERCHANT_API_SECRET (a dedicated, IP-restricted key)."
                )
            if self.database_url is None:
                errors.append("MERCHANT_ACTIONS_ENABLED=true requires DATABASE_URL (audit log).")
            if self.mock_data_enabled or self.market_data_provider is not ProviderName.BINANCE:
                errors.append(
                    "MERCHANT_ACTIONS_ENABLED=true requires live Binance market data "
                    "(MARKET_DATA_PROVIDER=binance, MOCK_DATA_ENABLED=false)."
                )
            if self.app_env is Environment.TEST:
                errors.append("MERCHANT_ACTIONS_ENABLED=true is refused with APP_ENV=test.")
            if (
                self.binance_merchant_api_key is not None
                and self.binance_api_key is not None
                and self.binance_merchant_api_key.get_secret_value()
                == self.binance_api_key.get_secret_value()
            ):
                errors.append(
                    "BINANCE_MERCHANT_API_KEY must be a different key from BINANCE_API_KEY."
                )
        if not self.merchant_dry_run:
            if not self.merchant_actions_enabled:
                errors.append("MERCHANT_DRY_RUN=false requires MERCHANT_ACTIONS_ENABLED=true.")
            if not self.merchant_live_send_acknowledged:
                errors.append(
                    "MERCHANT_DRY_RUN=false requires MERCHANT_LIVE_SEND_ACKNOWLEDGED=true "
                    "(every live-send gate of ADR 0022 §9 met)."
                )
            if online is None:
                errors.append(
                    "MERCHANT_DRY_RUN=false requires the verified MERCHANT_STATUS_*_CODE values."
                )
        return errors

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
    def ingestion_stale_after(self) -> int:
        """Seconds after which a live snapshot is STALE (default: three intervals)."""

        return self.ingestion_stale_after_seconds or 3 * self.ingestion_interval_seconds

    @property
    def database_required(self) -> bool:
        """The database is a mandatory dependency in production or whenever configured."""

        return self.is_production or self.database_url is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
