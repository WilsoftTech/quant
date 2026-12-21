"""Guards that the platform has no financial mutation capability (Phases 01-03A)."""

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
        for name in (
            "costs.py",
            "merchant.py",
            "opportunity.py",
            "opportunity_lifecycle.py",
            "profitability.py",
        )
    ]
    for folder in ("opportunities", "costs"):
        files += (APP_DIR / "services" / folder).rglob("*.py")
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


def test_only_the_gate_module_computes_net_figures() -> None:
    """Phase 03A: one module turns costs into a net result. Everything else reads its output."""

    gate = APP_DIR / "domain" / "profitability.py"
    creates = re.compile(
        r"\b(NetProjection|ProfitGate)\(|NetProjection\.model_(validate|construct)"
    )
    subtracts = re.compile(r"\bnet\w*\s*=[^=].*\s-\s")
    offenders = [
        f"{path.name}: {line.strip()}"
        for path in APP_DIR.rglob("*.py")
        if path != gate
        for line in path.read_text(encoding="utf-8").splitlines()
        if creates.search(line) or subtracts.search(line)
    ]
    assert offenders == []
    assert creates.search(gate.read_text(encoding="utf-8"))


def test_every_opportunity_a_route_returns_passes_the_gate_again() -> None:
    """Stored rows must go through ``present``; ``active`` and ``find`` already do."""

    source = (APP_DIR / "api" / "v1" / "routes.py").read_text(encoding="utf-8")
    assert source.count("repository.list_recent(") == source.count("engine.present(item)") == 1
    assert source.count("opportunities.present(stored)") == 1


def test_nothing_is_ever_labelled_realized() -> None:
    uses = [
        path.name
        for path in APP_DIR.rglob("*.py")
        if "PnlBasis.REALIZED" in path.read_text(encoding="utf-8")
    ]
    assert uses == []


def test_reviews_cannot_be_recorded_over_http() -> None:
    source = "\n".join(
        p.read_text(encoding="utf-8")
        for folder in ("api", "services/opportunities", "services/ingestion")
        for p in (APP_DIR / folder).rglob("*.py")
    )
    for writer in ("add_review", "add_tariff", "add_profile"):
        assert writer not in source, writer
