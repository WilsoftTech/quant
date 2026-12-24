"""Ingestion API endpoints without a database (database-backed tests: test_database.py)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_api import assert_error_contract


def test_ingestion_status_when_disabled(client: TestClient) -> None:
    response = client.get("/api/v1/ingestion/status")
    assert response.status_code == 200
    body = response.json()
    data = body["data"]
    assert data["enabled"] is False
    assert data["running"] is False
    assert data["queries"] == 6
    assert data["interval_seconds"] == 60
    assert data["payment_method_ids"] == ["MTNMobileMoney", "airtelmoney", "BANK"]
    assert data["storage_configured"] is False
    assert data["active_alerts"] == []
    assert data["retention"]["advertisement_days"] == 7
    assert body["meta"]["data_mode"] == "MOCK"


def test_latest_snapshots_are_empty_when_ingestion_is_disabled(client: TestClient) -> None:
    response = client.get("/api/v1/markets/snapshots/latest")
    assert response.status_code == 200
    assert response.json()["data"] == []
    assert response.json()["meta"]["data_mode"] == "MOCK"


def test_history_and_alerts_need_storage(client: TestClient) -> None:
    history = client.get(
        "/api/v1/markets/history",
        params={"direction": "USER_BUYS_ASSET", "payment_method": "MTNMobileMoney"},
    )
    assert history.status_code == 503
    assert_error_contract(history.json(), "SERVICE_UNAVAILABLE")
    alerts = client.get("/api/v1/alerts")
    assert alerts.status_code == 503
    assert_error_contract(alerts.json(), "SERVICE_UNAVAILABLE")


def test_history_parameters_are_validated(client: TestClient) -> None:
    for params in (
        {"direction": "BUY", "payment_method": "MTNMobileMoney"},
        {"direction": "USER_BUYS_ASSET", "payment_method": "MTN Mobile"},
        {"direction": "USER_BUYS_ASSET", "payment_method": "BANK", "hours": "0"},
        {"direction": "USER_BUYS_ASSET", "payment_method": "BANK", "hours": "73"},
        {"direction": "USER_BUYS_ASSET"},
    ):
        response = client.get("/api/v1/markets/history", params=params)
        assert response.status_code == 422, params
        assert_error_contract(response.json(), "VALIDATION_ERROR")
    bad_state = client.get("/api/v1/alerts", params={"state": "everything"})
    assert bad_state.status_code == 422


def test_aggregates_and_analytics_need_storage(client: TestClient) -> None:
    for path, params in (
        ("/api/v1/markets/history/aggregate", {"buy_method": "MTN", "sell_method": "MTN"}),
        ("/api/v1/analytics/summary", {}),
    ):
        response = client.get(path, params=params)
        assert response.status_code == 503, path
        assert_error_contract(response.json(), "SERVICE_UNAVAILABLE")


def test_aggregate_parameters_are_validated(client: TestClient) -> None:
    base = {"buy_method": "MTNMobileMoney", "sell_method": "airtelmoney"}
    for params in (
        {**base, "bucket": "15m"},
        {**base, "bucket": "5m", "hours": "73"},  # 5-minute buckets cover at most 72 h
        {**base, "bucket": "1h", "hours": "721"},
        {**base, "hours": "0"},
        {**base, "hours": "2161"},
        {"buy_method": "MTN Mobile", "sell_method": "MTN"},
        {"buy_method": "MTN"},
    ):
        response = client.get("/api/v1/markets/history/aggregate", params=params)
        # Validation runs before storage is needed, so 503 here would mean "accepted".
        assert response.status_code == 422, params
        assert_error_contract(response.json(), "VALIDATION_ERROR")
    for days in ("0", "31"):
        response = client.get("/api/v1/analytics/summary", params={"days": days})
        assert response.status_code == 422


def test_readiness_reports_ingestion_without_blocking(client: TestClient) -> None:
    body = client.get("/ready").json()
    ingestion = next(c for c in body["checks"] if c["name"] == "ingestion")
    assert ingestion == {
        "name": "ingestion",
        "mandatory": False,
        "status": "not_configured",
        "detail": "INGESTION_ENABLED is false.",
        "latency_ms": None,
    }
    assert body["status"] == "ready"


def test_system_info_reports_phase_two_and_ingestion_flag(client: TestClient) -> None:
    data = client.get("/api/v1/system/info").json()["data"]
    assert data["phase"] == "PHASE_05"
    assert data["ingestion_enabled"] is False
    planned = {i["name"]: i["planned_phase"] for i in data["integrations"]}
    assert planned["coingecko"] == "DEFERRED"
