from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.conftest import make_settings


def production(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "production",
        "market_data_provider": "binance",
        "binance_enabled": True,
        "mock_data_enabled": False,
        "database_url": "postgresql://user:pw@db.example/neondb?sslmode=require",
        "private_deployment_acknowledged": True,
        "cors_allowed_origins": '["https://quant.example.com"]',
    }
    values.update(overrides)
    return make_settings(**values)


def test_valid_development_mock_configuration() -> None:
    settings = make_settings()
    assert settings.market_data_provider.value == "mock"
    assert settings.docs_enabled is True
    assert settings.database_required is False


def test_mock_mode_must_be_explicitly_enabled() -> None:
    with pytest.raises(ValidationError, match="MOCK_DATA_ENABLED"):
        make_settings(mock_data_enabled=False)


def test_a_rejected_configuration_never_echoes_its_values() -> None:
    secret = "sk-test-DoNotEchoThisValue1234567890"
    with pytest.raises(ValidationError) as caught:
        make_settings(openai_api_key=secret, live_trading_enabled=True)
    message = str(caught.value)
    assert "read-only" in message
    assert secret not in message
    assert secret[-12:] not in message
    assert "input_value" not in message


def test_binance_provider_requires_binance_enabled() -> None:
    with pytest.raises(ValidationError, match="BINANCE_ENABLED"):
        make_settings(market_data_provider="binance", binance_enabled=False)


@pytest.mark.parametrize(
    "flag", ["live_trading_enabled", "withdrawals_enabled", "payment_automation_enabled"]
)
def test_financial_mutation_flags_cannot_be_enabled(flag: str) -> None:
    with pytest.raises(ValidationError, match="read-only"):
        make_settings(**{flag: True})


def test_valid_production_configuration() -> None:
    settings = production()
    assert settings.is_production
    assert settings.docs_enabled is False
    assert settings.database_required is True


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"market_data_provider": "mock", "mock_data_enabled": True}, "Mock market data"),
        ({"mock_data_enabled": True}, "Mock market data"),
        ({"database_url": None}, "DATABASE_URL is required"),
        ({"private_deployment_acknowledged": False}, "PRIVATE_DEPLOYMENT_ACKNOWLEDGED"),
        ({"app_debug": True}, "APP_DEBUG"),
        ({"cors_allowed_origins": "http://quant.example.com"}, "https"),
    ],
)
def test_production_rejects_unsafe_settings(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        production(**overrides)


def test_wildcard_cors_rejected() -> None:
    with pytest.raises(ValidationError, match="Wildcard"):
        make_settings(cors_allowed_origins='["*"]')


def test_cors_origins_accept_csv_and_json() -> None:
    csv = make_settings(cors_allowed_origins="http://localhost:3000, http://127.0.0.1:3000")
    assert csv.cors_allowed_origins == ["http://localhost:3000", "http://127.0.0.1:3000"]
    js = make_settings(cors_allowed_origins='["http://localhost:3000"]')
    assert js.cors_allowed_origins == ["http://localhost:3000"]


def test_cors_origin_with_path_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(cors_allowed_origins="http://localhost:3000/app")


@pytest.mark.parametrize(
    "url",
    ["http://www.binance.com", "https://evil.example.com", "https://www.binance.com/bapi"],
)
def test_binance_base_url_allow_list(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(binance_public_base_url=url)


def test_blank_secrets_become_none_and_secrets_are_masked() -> None:
    settings = make_settings(binance_api_key="", database_url="   ")
    assert settings.binance_api_key is None
    assert settings.database_url is None
    masked = make_settings(binance_api_key="abcdef123456")
    assert "abcdef123456" not in repr(masked)
    assert "abcdef123456" not in str(masked.model_dump())


def test_invalid_timezone_and_currency_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(app_timezone="Mars/Olympus")
    with pytest.raises(ValidationError):
        make_settings(default_fiat="XXX")


def test_environment_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOCK_DATA_ENABLED", "true")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "mock")
    monkeypatch.setenv("DEFAULT_FIAT", "UGX")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["http://localhost:3000"]')
    settings = Settings(_env_file=None)
    assert settings.mock_data_enabled is True
    assert settings.default_fiat == "UGX"


# --- Phase 02: ingestion ------------------------------------------------------------------

DB_URL = "postgresql://user:pw@db.example/neondb_test"
PSEUDONYM_KEY = "k" * 32


def test_ingestion_is_off_by_default_with_conservative_defaults() -> None:
    settings = make_settings()
    assert settings.ingestion_enabled is False
    assert settings.ingestion_interval_seconds == 60
    assert settings.ingestion_payment_methods == ["MTNMobileMoney", "airtelmoney", "BANK"]
    assert settings.ingestion_stale_after == 180
    assert settings.advertisement_retention_days == 7
    assert settings.market_summary_retention_days == 90


def test_enabled_ingestion_needs_a_database_and_a_pseudonym_key() -> None:
    with pytest.raises(ValidationError, match="requires DATABASE_URL"):
        make_settings(ingestion_enabled=True, advertiser_pseudonym_key=PSEUDONYM_KEY)
    with pytest.raises(ValidationError, match="ADVERTISER_PSEUDONYM_KEY"):
        make_settings(ingestion_enabled=True, database_url=DB_URL)
    with pytest.raises(ValidationError, match="ADVERTISER_PSEUDONYM_KEY"):
        make_settings(
            ingestion_enabled=True, database_url=DB_URL, advertiser_pseudonym_key="too-short"
        )
    settings = make_settings(
        ingestion_enabled=True, database_url=DB_URL, advertiser_pseudonym_key=PSEUDONYM_KEY
    )
    assert settings.ingestion_enabled is True
    assert PSEUDONYM_KEY not in repr(settings)


def test_polling_interval_cannot_go_below_thirty_seconds() -> None:
    with pytest.raises(ValidationError):
        make_settings(ingestion_interval_seconds=29)
    with pytest.raises(ValidationError):
        make_settings(ingestion_request_spacing_seconds=0.1)


def test_payment_methods_accept_csv_and_json_and_reject_bad_values() -> None:
    assert make_settings(
        ingestion_payment_methods="MTNMobileMoney, BANK"
    ).ingestion_payment_methods == [
        "MTNMobileMoney",
        "BANK",
    ]
    assert make_settings(ingestion_payment_methods='["airtelmoney"]').ingestion_payment_methods == [
        "airtelmoney"
    ]
    for bad in ("", "BANK,BANK", "MTN Mobile Money", "a;b"):
        with pytest.raises(ValidationError):
            make_settings(ingestion_payment_methods=bad)


def test_stale_window_and_retention_must_be_consistent() -> None:
    assert make_settings(ingestion_stale_after_seconds="").ingestion_stale_after == 180
    assert make_settings(ingestion_stale_after_seconds=600).ingestion_stale_after == 600
    with pytest.raises(ValidationError, match="INGESTION_STALE_AFTER_SECONDS"):
        make_settings(ingestion_interval_seconds=120, ingestion_stale_after_seconds=60)
    with pytest.raises(ValidationError, match="ADVERTISEMENT_RETENTION_DAYS"):
        make_settings(advertisement_retention_days=30, market_summary_retention_days=10)
