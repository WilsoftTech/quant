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
