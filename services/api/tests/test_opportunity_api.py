"""Opportunity, cost-profile and merchant endpoints without a database."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.opportunities.cost_profile import CostProfileError
from tests.conftest import client_for, make_settings
from tests.test_api import assert_error_contract

EXAMPLE_PROFILE = Path(__file__).resolve().parents[1] / "cost_profiles" / "example.toml"
UNKNOWN_ID = "00000000-0000-4000-8000-000000000000"


def test_active_opportunities_are_empty_when_ingestion_is_off(client: TestClient) -> None:
    response = client.get("/api/v1/opportunities")
    assert response.status_code == 200
    assert response.json()["data"] == []
    assert response.json()["meta"]["data_mode"] == "MOCK"


def test_history_and_merchant_detail_need_storage(client: TestClient) -> None:
    history = client.get("/api/v1/opportunities", params={"state": "all"})
    assert history.status_code == 503
    assert_error_contract(history.json(), "SERVICE_UNAVAILABLE")
    merchant = client.get(f"/api/v1/merchants/{'a' * 32}")
    assert merchant.status_code == 503
    assert_error_contract(merchant.json(), "SERVICE_UNAVAILABLE")


def test_parameters_are_validated(client: TestClient) -> None:
    assert client.get("/api/v1/opportunities", params={"state": "open"}).status_code == 422
    assert client.get("/api/v1/opportunities", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/opportunities/not-a-uuid").status_code == 422
    assert client.get("/api/v1/merchants/NOT-A-PSEUDONYM").status_code == 422


def test_unknown_opportunity_is_404(client: TestClient) -> None:
    response = client.get(f"/api/v1/opportunities/{UNKNOWN_ID}")
    assert response.status_code == 404
    assert_error_contract(response.json(), "NOT_FOUND")


def test_engine_status_without_cost_profile(client: TestClient) -> None:
    data = client.get("/api/v1/opportunities/engine").json()["data"]
    assert data["enabled"] is False
    assert data["cost_profile"] is None
    assert data["thresholds"] == {
        "min_net_profit": "0",
        "min_net_return_ratio": "0",
        "min_counterparty_score": "0",
    }
    assert data["max_per_rail_pair"] == 5
    assert data["retention_days"] == 90
    assert "not financial advice" in data["disclaimer"]
    profile = client.get("/api/v1/cost-profile").json()["data"]
    assert profile == {"configured": False, "profile": None, "unknown_items": []}
    assert client.get("/api/v1/merchants").json()["data"] == []


def test_configured_cost_profile_is_reported_exactly() -> None:
    settings = make_settings(cost_profile_path=str(EXAMPLE_PROFILE))
    with client_for(settings) as client:
        data = client.get("/api/v1/cost-profile").json()["data"]
        assert data["configured"] is True
        profile = data["profile"]
        assert profile["version"] == "example-0"
        assert profile["capital_ceiling"] == "1000000"
        assert profile["rails"]["airtelmoney"]["send_fee"]["ratio"] == "0.005"
        assert profile["p2p_fees"]["buy_taker_fee_ratio"] is None
        assert "p2p_fees.buy_taker_fee_ratio" in data["unknown_items"]
        assert "rails.BANK.send_fee" in data["unknown_items"]
        engine = client.get("/api/v1/opportunities/engine").json()["data"]
        assert engine["cost_profile"]["version"] == "example-0"
        assert len(engine["cost_profile"]["content_sha256"]) == 64


def test_invalid_cost_profile_stops_start_up(tmp_path: Path) -> None:
    broken = tmp_path / "broken.local.toml"
    broken.write_text('version = "x"\n', encoding="utf-8")
    settings = make_settings(cost_profile_path=str(broken))
    with pytest.raises(CostProfileError), client_for(settings):
        pass


def test_thresholds_are_exact_decimals_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPPORTUNITY_MIN_NET_RETURN_RATIO", "0.0025")
    monkeypatch.setenv("OPPORTUNITY_MIN_NET_PROFIT", "1500")
    settings = make_settings()
    assert str(settings.opportunity_min_net_return_ratio) == "0.0025"
    with pytest.raises(ValueError):
        make_settings(opportunity_min_net_return_ratio="1.5")
