from __future__ import annotations

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import client_for, fixture_bytes, make_settings

V1 = "/api/v1"


def assert_error_contract(body: dict[str, object], code: str) -> None:
    assert set(body) == {"error"}
    error = body["error"]
    assert isinstance(error, dict)
    assert error["code"] == code
    assert isinstance(error["message"], str)
    assert error["request_id"]


# --- startup, health, readiness -------------------------------------------------------------


def test_app_starts_and_health_is_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.5.0"


def test_ready_without_database_in_development(client: TestClient) -> None:
    response = client.get("/ready")
    assert response.status_code == 200
    checks = {c["name"]: c for c in response.json()["checks"]}
    assert checks["database"]["status"] == "not_configured"
    assert checks["database"]["mandatory"] is False
    assert checks["provider:mock"]["mandatory"] is False


def test_ready_fails_when_configured_database_is_unreachable() -> None:
    settings = make_settings(
        # Port 1 on localhost: nothing listens there, the connection is refused immediately.
        database_url="postgresql://user:secret-pw@127.0.0.1:1/wilsoft_quant_test",
        database_connect_timeout_seconds=2,
    )
    with client_for(settings) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    database = next(c for c in body["checks"] if c["name"] == "database")
    assert database == {
        "name": "database",
        "mandatory": True,
        "status": "failed",
        "detail": "Database is unreachable.",
        "latency_ms": database["latency_ms"],
    }
    assert "secret-pw" not in response.text
    assert "127.0.0.1" not in response.text


def test_provider_failure_does_not_block_readiness() -> None:
    settings = make_settings(
        market_data_provider="binance", binance_enabled=True, mock_data_enabled=False
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(503))
    with client_for(settings, transport) as client:
        assert client.get(f"{V1}/providers/binance/health").json()["data"]["status"] == (
            "UNAVAILABLE"
        )
        response = client.get("/ready")
    assert response.status_code == 200
    provider = next(c for c in response.json()["checks"] if c["name"] == "provider:binance")
    assert provider["status"] == "failed"
    assert provider["mandatory"] is False


# --- v1 endpoints ---------------------------------------------------------------------------


def test_system_info_reports_mock_mode_and_safety(client: TestClient) -> None:
    response = client.get(f"{V1}/system/info")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"data", "meta"}
    data = body["data"]
    assert data["data_mode"] == "MOCK"
    assert data["active_provider"] == "mock"
    assert data["phase"] == "PHASE_08"
    assert data["timezone"] == "Africa/Kampala"
    assert data["default_pair"] == {"asset": "USDT", "fiat": "UGX"}
    assert data["authentication"] == "not_implemented"
    assert data["safety"] == {
        "read_only": True,
        "live_trading_enabled": False,
        "withdrawals_enabled": False,
        "payment_automation_enabled": False,
        "financial_mutation_endpoints": 0,
    }
    statuses = {i["name"]: i["status"] for i in data["integrations"]}
    assert statuses.pop("telegram_alerts") == "disabled"  # Phase 05: off unless configured
    assert statuses.pop("ai_intelligence") == "disabled"  # Phase 08: off unless configured
    assert all(status == "reserved_inactive" for status in statuses.values())
    assert body["meta"]["request_id"] == response.headers["X-Request-ID"]


def test_providers_list(client: TestClient) -> None:
    data = client.get(f"{V1}/providers").json()["data"]
    providers = {p["id"]: p for p in data}
    assert providers["mock"]["active"] is True
    assert providers["mock"]["data_mode"] == "MOCK"
    assert providers["binance"]["enabled"] is False
    assert providers["binance"]["data_mode"] == "LIVE"
    statuses = {c["capability"]: c["status"] for c in providers["binance"]["capabilities"]}
    assert statuses["ADVERTISEMENT_SEARCH"] == "VERIFIED_LIVE"
    assert statuses["ORDER_PLACEMENT"] == "UNSUPPORTED"


def test_provider_health_mock_and_disabled(client: TestClient) -> None:
    mock = client.get(f"{V1}/providers/mock/health").json()
    assert mock["data"]["status"] == "HEALTHY"
    assert mock["meta"]["data_mode"] == "MOCK"
    disabled = client.get(f"{V1}/providers/binance/health").json()
    assert disabled["data"]["status"] == "DISABLED"


def test_provider_health_is_cached() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, content=fixture_bytes("binance/trade_methods_ugx.json"))

    settings = make_settings(
        market_data_provider="binance", binance_enabled=True, mock_data_enabled=False
    )
    with client_for(settings, httpx.MockTransport(handler)) as client:
        first = client.get(f"{V1}/providers/binance/health").json()["data"]
        second = client.get(f"{V1}/providers/binance/health").json()["data"]
    assert len(calls) == 1
    assert (first["cached"], second["cached"]) == (False, True)


def test_unknown_provider_returns_error_contract(client: TestClient) -> None:
    response = client.get(f"{V1}/providers/kraken/health")
    assert response.status_code == 404
    assert_error_contract(response.json(), "NOT_FOUND")


def test_invalid_provider_id_returns_validation_error(client: TestClient) -> None:
    response = client.get(f"{V1}/providers/BAD$ID/health")
    assert response.status_code == 422
    assert_error_contract(response.json(), "VALIDATION_ERROR")


def test_unknown_route_returns_error_contract(client: TestClient) -> None:
    response = client.get(f"{V1}/does-not-exist")
    assert response.status_code == 404
    assert_error_contract(response.json(), "NOT_FOUND")


def test_markets_supported_mock_is_labelled(client: TestClient) -> None:
    body = client.get(f"{V1}/markets/supported").json()
    assert body["meta"]["data_mode"] == "MOCK"
    market = body["data"][0]
    assert market["symbol"] == "USDT/UGX"
    assert market["data_mode"] == "MOCK"
    assert market["freshness"]["state"] == "MOCK"
    assert "Simulation" in market["note"]
    assert all("(simulated)" in m["name"] for m in market["payment_methods"])


def test_markets_supported_live_provider_failure_never_falls_back_to_mock() -> None:
    settings = make_settings(
        market_data_provider="binance",
        binance_enabled=True,
        # Mock is enabled too, to prove it is NOT used as a fallback.
        mock_data_enabled=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout", request=request)

    with client_for(settings, httpx.MockTransport(handler)) as client:
        response = client.get(f"{V1}/markets/supported")
    assert response.status_code == 200
    body = response.json()
    assert body["meta"]["data_mode"] == "LIVE"
    market = body["data"][0]
    assert market["provider_id"] == "binance"
    assert market["availability"] == "UNAVAILABLE"
    assert market["freshness"]["state"] == "UNAVAILABLE"
    assert market["payment_methods"] == []
    assert market["error"]["code"] == "PROVIDER_TIMEOUT"
    assert "simulated" not in response.text.lower()


def test_markets_supported_live_success_from_recorded_response() -> None:
    settings = make_settings(
        market_data_provider="binance", binance_enabled=True, mock_data_enabled=False
    )
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, content=fixture_bytes("binance/trade_methods_ugx.json"))
    )
    with client_for(settings, transport) as client:
        market = client.get(f"{V1}/markets/supported").json()["data"][0]
    assert market["availability"] == "AVAILABLE"
    assert market["freshness"]["state"] == "LIVE"
    assert {"MTNMobileMoney", "airtelmoney"} <= {m["identifier"] for m in market["payment_methods"]}


# --- cross-cutting: request IDs, headers, CORS, rate limiting, errors ------------------------


def test_request_id_is_generated_and_propagated(client: TestClient) -> None:
    generated = client.get("/health").headers["X-Request-ID"]
    assert len(generated) == 32
    echoed = client.get("/health", headers={"X-Request-ID": "trace-abc-12345"})
    assert echoed.headers["X-Request-ID"] == "trace-abc-12345"
    sanitized = client.get("/health", headers={"X-Request-ID": "bad id\nwith newline"})
    assert sanitized.headers["X-Request-ID"] != "bad id\nwith newline"


def test_security_headers(client: TestClient) -> None:
    headers = client.get(f"{V1}/system/info").headers
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "server" not in {k.lower() for k in headers} or "uvicorn" not in headers.get(
        "server", ""
    )


def test_large_responses_are_compressed_and_keep_their_headers(client: TestClient) -> None:
    response = client.get(f"{V1}/providers", headers={"Accept-Encoding": "gzip"})
    assert response.headers["Content-Encoding"] == "gzip"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Request-ID"]
    assert response.json()["data"]  # transparently decoded
    small = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in small.headers  # below 1 KB: not worth compressing


def test_cors_allows_configured_origin_only(client: TestClient) -> None:
    allowed = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    denied = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in denied.headers
    preflight = client.options(
        f"{V1}/system/info",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 400  # only GET is allowed cross-origin


def test_rate_limit_returns_error_contract() -> None:
    settings = make_settings(rate_limit_enabled=True, rate_limit_requests_per_minute=2)
    with client_for(settings) as client:
        assert client.get(f"{V1}/system/info").status_code == 200
        assert client.get(f"{V1}/system/info").status_code == 200
        limited = client.get(f"{V1}/system/info")
        assert client.get("/health").status_code == 200  # probes are exempt
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["X-Request-ID"]
    assert_error_contract(limited.json(), "RATE_LIMITED")


def test_unhandled_errors_do_not_leak_internals() -> None:
    app: FastAPI = create_app(make_settings())

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("password=hunter2 at /srv/internal/path.py")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert_error_contract(response.json(), "INTERNAL_ERROR")
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text
    assert "/srv/internal" not in response.text


def test_docs_disabled_in_production() -> None:
    settings = make_settings(
        app_env="production",
        market_data_provider="binance",
        binance_enabled=True,
        mock_data_enabled=False,
        database_url="postgresql://u:p@127.0.0.1:1/x_test",
        private_deployment_acknowledged=True,
        cors_allowed_origins="https://quant.example.com",
    )
    app = create_app(settings)
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/docs" not in paths
    assert "/openapi.json" not in paths


def test_docs_enabled_in_development(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert "/api/v1/system/info" in spec["paths"]


def test_secrets_never_appear_in_responses() -> None:
    settings = make_settings(
        binance_api_key="BINANCE-KEY-SHOULD-NOT-LEAK",
        binance_api_secret="BINANCE-SECRET-SHOULD-NOT-LEAK",
        telegram_bot_token="TELEGRAM-TOKEN-SHOULD-NOT-LEAK",
    )
    with client_for(settings) as client:
        bodies = [
            client.get(path).text
            for path in (
                "/health",
                "/ready",
                f"{V1}/system/info",
                f"{V1}/providers",
                f"{V1}/providers/mock/health",
                f"{V1}/markets/supported",
                "/openapi.json",
            )
        ]
    for body in bodies:
        assert "SHOULD-NOT-LEAK" not in body
