"""Phase 07 API surface and portfolio read model (no database)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.domain.ledger import cycle_result
from app.domain.ledger_sources import OrderSide, order_entry
from app.domain.portfolio import ValuationState
from app.services.container import reconciliation_rules
from app.services.ledger.repository import AccountBalance
from app.services.ledger.views import portfolio_view
from tests.conftest import client_for, make_settings
from tests.ledger_helpers import EXAMPLE_CONFIG, T0, accounts, order
from tests.test_ledger_domain import snapshot

D = Decimal
ROUTES = (
    "/api/v1/ledger/trial-balance",
    "/api/v1/ledger/entries",
    "/api/v1/ledger/cycles",
    "/api/v1/reconciliation",
    "/api/v1/portfolio",
)


@pytest.mark.parametrize("path", ROUTES)
def test_ledger_routes_need_the_database(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_reconciliation_rules_come_from_the_ledger_file(tmp_path: Path) -> None:
    rules = reconciliation_rules(make_settings(ledger_config_file=str(EXAMPLE_CONFIG)))
    assert rules.window_minutes == 120
    assert reconciliation_rules(make_settings()).timezone == "Africa/Kampala"
    broken = tmp_path / "ledger.toml"
    broken.write_text("[reconciliation]\nwindow_minutes = -1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="LEDGER_CONFIG_FILE"):
        reconciliation_rules(make_settings(ledger_config_file=str(broken)))
    with (
        pytest.raises(ValueError, match="LEDGER_CONFIG_FILE"),
        client_for(make_settings(ledger_config_file=str(broken))),
    ):
        pass


def _balances(nets: dict[str, str]) -> list[AccountBalance]:
    a = accounts()
    return [AccountBalance(a[code], D(net), 1) for code, net in nets.items()]


def test_the_portfolio_values_usdt_at_the_conservative_bid() -> None:
    balances = _balances(
        {
            "assets:mtn:ugx": "500000",
            "assets:airtel:ugx": "250000",
            "assets:binance:usdt": "100",
            "clearing:p2p:ugx": "-1000",
            "expenses:fees:mtn:ugx": "1500",
            "expenses:fees:binance:usdt": "0.1",
            "equity:opening:ugx": "-750000",
        }
    )
    a = accounts()
    buy = order_entry(order("1"), a)
    sell = order_entry(order("2", side=OrderSide.SELL, fiat_total="383000"), a)
    assert buy is not None
    assert sell is not None
    view = portfolio_view(
        balances=balances,
        cycles=[cycle_result("c", [buy, sell], a)],
        snapshots=[snapshot("MTNMobileMoney", "3790"), snapshot("airtelmoney", "3780")],
        fiat="UGX",
        now=T0,
        stale_after_seconds=180,
    )
    assert view.books == "REAL"
    assert view.capital == D(500000 + 250000 + 378000)
    assert view.capital_complete
    assert sum((h.share or D(0) for h in view.holdings), D(0)) == pytest.approx(D(1))
    assert [h.account for h in view.holdings] == [
        "assets:mtn:ugx",
        "assets:airtel:ugx",
        "assets:binance:usdt",
    ]
    assert all(h.account != "clearing:p2p:ugx" for h in view.holdings)
    assert [(c.currency, c.amount) for c in view.clearing] == [("UGX", D(-1000))]
    assert [(r.currency, r.amount) for r in view.realised] == [("UGX", D(3000))]
    assert (view.closed_cycles, view.open_cycles) == (1, 0)
    assert {(c.currency, c.amount) for c in view.costs} == {("UGX", D(1500)), ("USDT", D("0.1"))}
    [usdt] = view.valuations
    assert usdt.quote is not None
    assert usdt.quote.price == D(3780)
    assert view.valuation_data_mode == "LIVE"


def test_without_fresh_prices_capital_is_not_claimed() -> None:
    view = portfolio_view(
        balances=_balances({"assets:mtn:ugx": "500000", "assets:binance:usdt": "100"}),
        cycles=[],
        snapshots=[snapshot("MTNMobileMoney", "3790", age=10_000)],
        fiat="UGX",
        now=T0,
        stale_after_seconds=180,
    )
    assert view.capital is None
    assert not view.capital_complete
    assert all(h.share is None for h in view.holdings)
    assert view.valuations[0].state is ValuationState.UNKNOWN
    assert view.valuation_data_mode is None
