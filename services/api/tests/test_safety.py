"""Guards that the platform has no financial mutation capability (Phases 01-03)."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

from fastapi.routing import APIRoute

from app.main import create_app
from app.providers.base import MarketDataProvider
from tests.conftest import make_settings

APP_DIR = Path(__file__).resolve().parents[1] / "app"
FORBIDDEN_ROUTE_WORDS = re.compile(
    r"(order|trade|withdraw|transfer|release|payment|pay|escrow|cancel|confirm|ads?/post)",
    re.IGNORECASE,
)


def test_only_read_only_http_methods_are_exposed() -> None:
    app = create_app(make_settings())
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert (route.methods or set()) <= {"GET", "HEAD"}, route.path


def test_no_route_suggests_a_financial_mutation() -> None:
    app = create_app(make_settings())
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert not FORBIDDEN_ROUTE_WORDS.search(route.path), route.path


def test_provider_contract_has_no_mutation_methods() -> None:
    methods = {
        name for name, _ in inspect.getmembers(MarketDataProvider, inspect.isfunction)
    } | set(MarketDataProvider.__abstractmethods__)
    mutation = re.compile(r"(place|create|cancel|release|withdraw|transfer|post|update|confirm)")
    assert not [m for m in methods if mutation.search(m)]


def test_provider_code_never_calls_signed_or_write_endpoints() -> None:
    from app.providers.binance import client

    paths = [v for k, v in vars(client).items() if k.startswith("PATH_")]
    assert paths
    assert all(p.startswith("/bapi/c2c/v1/public/c2c/agent/") for p in paths)

    source = "\n".join(p.read_text(encoding="utf-8") for p in (APP_DIR / "providers").rglob("*.py"))
    for forbidden in (".post(", ".put(", ".patch(", ".delete(", "hmac", "X-MBX-APIKEY"):
        assert forbidden not in source, forbidden


def test_opportunity_engine_cannot_reach_any_provider() -> None:
    """Phase 03: the engine analyses stored snapshots only. It has no network client, no
    provider calls and no write capability."""

    files = [
        APP_DIR / "domain" / name
        for name in ("costs.py", "merchant.py", "opportunity.py", "opportunity_lifecycle.py")
    ] + list((APP_DIR / "services" / "opportunities").rglob("*.py"))
    source = "\n".join(p.read_text(encoding="utf-8") for p in files)
    for forbidden in (
        "import httpx",
        "from httpx",
        "get_advertisements",
        ".post(",
        ".put(",
        ".patch(",
        "hmac",
        "X-MBX-APIKEY",
        "api_key",
    ):
        assert forbidden not in source, forbidden
