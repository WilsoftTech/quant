"""Shared fixtures for the Phase 07 tests. Every amount, name and number here is fictitious."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.ledger import Account, Chart
from app.domain.ledger_sources import (
    AdvertisementRole,
    C2COrder,
    OrderSide,
    OrderStatus,
)
from app.services.ledger.files import LedgerConfig, load_ledger_config

SERVICE_DIR = Path(__file__).resolve().parents[1]
EXAMPLE_CONFIG = SERVICE_DIR / "ledger" / "ledger.example.toml"
EXAMPLE_OPENING = SERVICE_DIR / "ledger" / "opening.example.toml"
T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
D = Decimal


def config() -> LedgerConfig:
    return load_ledger_config(EXAMPLE_CONFIG)


def chart() -> Chart:
    return config().chart()


def accounts() -> dict[str, Account]:
    return chart().by_code()


def order(
    number: str = "1001",
    *,
    side: OrderSide = OrderSide.BUY,
    quantity: str = "100",
    fiat_total: str = "380000",
    status: OrderStatus = OrderStatus.COMPLETED,
    at: datetime = T0,
    commission: str = "0",
    rail: str | None = "MTNMobileMoney",
    role: AdvertisementRole | None = AdvertisementRole.TAKER,
) -> C2COrder:
    return C2COrder(
        order_number=number,
        side=side,
        asset="USDT",
        fiat="UGX",
        quantity=D(quantity),
        fiat_total=D(fiat_total),
        unit_price=(D(fiat_total) / D(quantity)).quantize(D("0.01")),
        status=status,
        created_at=at,
        commission=D(commission),
        payment_method=rail,
        advertisement_role=role,
    )


def raw_order(number: str, **overrides: Any) -> dict[str, Any]:
    """An order as the documented listUserOrderHistory response carries it."""

    base: dict[str, Any] = {
        "orderNumber": number,
        "advNo": "11218246497340923904",
        "tradeType": "BUY",
        "asset": "USDT",
        "fiat": "UGX",
        "fiatSymbol": "USh",
        "amount": "100.00000000",
        "totalPrice": "380000.00000000",
        "unitPrice": "3800",
        "orderStatus": "COMPLETED",
        "createTime": int((T0 - datetime(1970, 1, 1, tzinfo=UTC)) / timedelta(milliseconds=1)),
        "commission": "0",
        "counterPartNickName": "Fictitious***",
        "payMethodName": "MTNMobileMoney",
        "additionalKycVerify": 0,
        "takerCommissionRate": "0",
        "takerCommission": "0",
        "takerAmount": "100",
        "advertisementRole": "TAKER",
    }
    base.update(overrides)
    return base
