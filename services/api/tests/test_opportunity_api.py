"""Opportunity, cost-profile and merchant endpoints without a database."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings
from tests.test_api import assert_error_contract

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


def test_engine_status_without_verified_costs(client: TestClient) -> None:
    data = client.get("/api/v1/opportunities/engine").json()["data"]
    assert data["enabled"] is False
    assert data["costs"]["ready_rail_pairs"] == 0
    assert data["costs"]["settlement_profile_version"] is None
    assert data["thresholds"] == {
        "min_net_profit": "0",
        "min_net_return_ratio": "0",
        "min_counterparty_score": "0",
    }
    assert data["max_per_rail_pair"] == 5
    assert data["retention_days"] == 90
    assert "not financial advice" in data["disclaimer"]
    assert client.get("/api/v1/merchants").json()["data"] == []


def test_cost_profiles_without_a_database_block_everything(client: TestClient) -> None:
    data = client.get("/api/v1/cost-profiles").json()["data"]
    assert data["storage_configured"] is False
    assert data["tariffs"] == []
    assert data["settlement_profile"] is None
    assert data["profile_problem"]["code"] == "COST_DATA_UNAVAILABLE"
    assert data["readiness"]
    assert not any(pair["ready"] for pair in data["readiness"])
    missing = client.get("/api/v1/cost-profiles/tariffs/mtn-ug-wallet-send")
    assert missing.status_code == 404
    assert client.get("/api/v1/cost-profiles/tariffs/NOT%20A%20KEY").status_code == 422
    assert client.get("/api/v1/cost-profile").status_code == 404  # replaced


SIMULATION = {
    "buy_rail": "MTNMobileMoney",
    "sell_rail": "MTNMobileMoney",
    "quantity": "200",
    "buy_price": "3700",
    "sell_price": "3760",
}


def test_simulation_reports_blockers_and_never_a_profit(client: TestClient) -> None:
    response = client.get("/api/v1/cost-profiles/simulation", params=SIMULATION)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["fiat_paid"] == "740000"
    assert data["route"]["total_costs"] is None
    assert data["route"]["blockers"][0]["code"] == "COST_DATA_UNAVAILABLE"
    names = {*data, *data["route"]}
    assert not {name for name in names if "net" in name or "profit" in name}
    for bad in ({"quantity": "0"}, {"quantity": "-1"}, {"buy_price": "NaN"}, {"buy_role": "X"}):
        broken = client.get("/api/v1/cost-profiles/simulation", params={**SIMULATION, **bad})
        assert broken.status_code == 422, bad


def test_thresholds_are_exact_decimals_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPPORTUNITY_MIN_NET_RETURN_RATIO", "0.0025")
    monkeypatch.setenv("OPPORTUNITY_MIN_NET_PROFIT", "1500")
    settings = make_settings()
    assert str(settings.opportunity_min_net_return_ratio) == "0.0025"
    with pytest.raises(ValueError):
        make_settings(opportunity_min_net_return_ratio="1.5")
