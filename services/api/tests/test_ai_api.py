"""AI endpoints without a database: they say what is missing, and stay read-only."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import client_for, make_settings

V1 = "/api/v1"


def test_ai_status_without_storage(client: TestClient) -> None:
    response = client.get(f"{V1}/ai/status")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["enabled"] is False
    assert data["storage_configured"] is False
    assert data["provider"] == "ollama"
    assert data["local"] is True
    assert data["destination"] == "localhost:11434"
    assert data["requests_today"] is None
    assert data["anomaly_detection_enabled"] is False
    assert data["prompt_versions"] == ["commentary-v1", "answer-v1"]
    assert "Not financial advice" in data["label"]


def test_ai_reads_need_storage(client: TestClient) -> None:
    for path in ("/ai/outputs", "/ai/anomalies"):
        response = client.get(f"{V1}{path}")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_ai_inputs_are_validated(client: TestClient) -> None:
    assert client.get(f"{V1}/ai/outputs/not-a-uuid").status_code == 422
    assert client.get(f"{V1}/ai/outputs", params={"kind": "TRADE"}).status_code == 422
    assert client.get(f"{V1}/ai/anomalies", params={"hours": 0}).status_code == 422


def test_questions_cannot_be_asked_over_http() -> None:
    with client_for(make_settings()) as client:
        for method in ("post", "put", "patch", "delete"):
            response = getattr(client, method)(f"{V1}/ai/outputs")
            assert response.status_code == 405, method
