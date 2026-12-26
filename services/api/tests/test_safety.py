"""Guards that the platform has no financial mutation capability (Phases 01-09).

Phase 09 (ADR 0022) adds one exception, pinned in test_merchant_safety.py: the merchant package
may change one ad at a time, from the operator CLI only."""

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


def test_market_data_providers_never_call_signed_or_write_endpoints() -> None:
    from app.providers.binance import client

    paths = [v for k, v in vars(client).items() if k.startswith("PATH_")]
    assert paths
    assert all(p.startswith("/bapi/c2c/v1/public/c2c/agent/") for p in paths)

    # Excluded: the signed read-only client (tested below) and the AI text-model adapters, which
    # are not market-data providers and must POST to a model API (test_ai_safety.py pins them).
    # Phase 09: the merchant client (ADR 0022) is pinned by test_merchant_safety.py.
    excluded = (
        APP_DIR / "providers" / "binance_account",
        APP_DIR / "providers" / "ai",
        APP_DIR / "providers" / "binance_merchant",
    )
    source = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (APP_DIR / "providers").rglob("*.py")
        if not any(folder in p.parents for folder in excluded)
    )
    for forbidden in (".post(", ".put(", ".patch(", ".delete(", "hmac", "X-MBX-APIKEY"):
        assert forbidden not in source, forbidden


def test_signing_happens_in_the_account_history_module_only() -> None:
    """Phase 07 (ADR 0018) and Phase 09 (ADR 0022): two modules sign, nothing else does."""

    signing = (
        APP_DIR / "providers" / "binance_account",
        APP_DIR / "providers" / "binance_merchant",
    )
    # Keyed HMACs that sign no request: advertiser pseudonyms (Phase 02, ADR 0008) and the
    # operator's TOTP codes (Phase 09, ADR 0023).
    not_requests = (APP_DIR / "domain" / "ingestion.py", APP_DIR / "domain" / "totp.py")
    offenders = [
        str(path.relative_to(APP_DIR))
        for path in APP_DIR.rglob("*.py")
        if not any(folder in path.parents for folder in signing)
        and re.search(
            r"X-MBX-APIKEY|signature=" + ("" if path in not_requests else r"|\bhmac\b"),
            path.read_text(encoding="utf-8"),
        )
    ]
    assert offenders == []


def test_the_signed_client_reads_two_documented_paths_with_get_only() -> None:
    from app.providers.binance_account import client

    paths = {v for k, v in vars(client).items() if k.startswith("PATH_")}
    assert paths == {
        "/sapi/v1/c2c/orderMatch/listUserOrderHistory",
        "/sapi/v1/account/apiRestrictions",
    }
    assert paths == client.SIGNED_PATHS
    source = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (APP_DIR / "providers" / "binance_account").rglob("*.py")
    )
    for forbidden in (".post(", ".put(", ".patch(", ".delete(", ".request(", ".stream("):
        assert forbidden not in source, forbidden
    assert not re.search(r"(?<![\w])method\s*=", source)
    # The httpx client is used in one place, with GET.
    client_source = (APP_DIR / "providers" / "binance_account" / "client.py").read_text("utf-8")
    assert client_source.count("self._client.") - client_source.count("self._client.aclose") == 1
    assert client_source.count("await self._client.get(") == 1


def test_the_api_process_never_loads_the_signed_client() -> None:
    """Keys stay out of the API: only the operator CLI builds the signed client."""

    signed = APP_DIR / "providers" / "binance_account"
    importers = [
        str(path.relative_to(APP_DIR))
        for path in APP_DIR.rglob("*.py")
        if signed not in path.parents
        and "providers.binance_account" in path.read_text(encoding="utf-8")
    ]
    assert importers == []


def test_account_history_contract_has_no_mutation_methods() -> None:
    from app.providers.account_history import AccountHistoryProvider

    methods = {
        name for name, _ in inspect.getmembers(AccountHistoryProvider, inspect.isfunction)
    } | set(AccountHistoryProvider.__abstractmethods__)
    mutation = re.compile(
        r"(place|create|cancel|release|withdraw|transfer|post|update|confirm|pay)"
    )
    assert not [m for m in methods if mutation.search(m)]


def test_ledger_code_cannot_reach_a_market_data_provider() -> None:
    files = [
        APP_DIR / "domain" / n for n in ("ledger.py", "ledger_sources.py", "reconciliation.py")
    ]
    files += [APP_DIR / "domain" / "portfolio.py"]
    files += (APP_DIR / "services" / "ledger").rglob("*.py")
    source = "\n".join(p.read_text(encoding="utf-8") for p in files)
    for forbidden in ("import httpx", "from httpx", "get_advertisements", ".post(", ".put("):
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
