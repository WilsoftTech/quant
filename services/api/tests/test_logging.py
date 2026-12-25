from __future__ import annotations

import json
import logging

import pytest

from app.core.logging import (
    REDACTED,
    ContextFilter,
    JsonFormatter,
    RedactionFilter,
    redact_text,
    redact_value,
    request_id_var,
)


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("GET /sapi?timestamp=1&signature=abc123def456", "abc123def456"),
        ("X-MBX-APIKEY: vmPUZE6mv9SD5VNHk4HlWFsOr", "vmPUZE6mv9SD5VNHk4HlWFsOr"),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload", "eyJhbGciOiJIUzI1NiJ9"),
        ("api_key=sk-live-1234567890", "sk-live-1234567890"),
        ('password="p@ss w0rd"', "p@ss w0rd"),
        ("postgresql://neondb_owner:npg_S3cr3t@ep-x.neon.tech/neondb", "npg_S3cr3t"),
        ("telegram token=123456:ABC-DEF", "123456:ABC-DEF"),
    ],
)
def test_redact_text(raw: str, secret: str) -> None:
    redacted = redact_text(raw)
    assert secret not in redacted
    assert REDACTED in redacted


def test_redact_text_keeps_ordinary_text() -> None:
    text = "provider binance returned 10 payment methods for UGX in 230 ms"
    assert redact_text(text) == text


def test_redact_structured_values() -> None:
    assert redact_value("binance_api_secret", "abc") == REDACTED
    assert redact_value("headers", {"Authorization": "Bearer x", "Accept": "json"}) == {
        "Authorization": REDACTED,
        "Accept": "json",
    }
    assert redact_value("provider", "binance") == "binance"


@pytest.mark.parametrize(
    "key",
    ["ledger_encryption_keys", "LEDGER_ENCRYPTION_KEYS", "counterparty", "memo", "phone_number"],
)
def test_ledger_secrets_and_personal_fields_are_redacted(key: str) -> None:
    assert redact_value(key, "Jane Example 0772000000") == REDACTED
    assert "s3cretFernetKey" not in redact_text(f"{key}=s3cretFernetKey")


def test_json_log_record_is_structured_and_redacted() -> None:
    record = logging.LogRecord(
        "app.test", logging.WARNING, __file__, 1, "calling with api_key=%s", ("SECRETVALUE",), None
    )
    record.provider = "binance"
    record.database_url = "postgresql://u:pw@host/db"
    token = request_id_var.set("req-12345678")
    try:
        ContextFilter("wilsoft-quant-api", "test").filter(record)
        RedactionFilter().filter(record)
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert payload["service"] == "wilsoft-quant-api"
    assert payload["environment"] == "test"
    assert payload["request_id"] == "req-12345678"
    assert payload["level"] == "WARNING"
    assert payload["provider"] == "binance"
    assert payload["database_url"] == REDACTED
    assert "SECRETVALUE" not in json.dumps(payload)
    assert payload["timestamp"].endswith("+00:00")
