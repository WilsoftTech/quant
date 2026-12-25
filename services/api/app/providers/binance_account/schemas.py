"""Response schemas of the documented signed endpoints (Phase 07).

Source: Binance developer documentation, read 2026-12-25 (docs/api/BINANCE_C2C_ORDER_HISTORY.md):

* ``GET /sapi/v1/c2c/orderMatch/listUserOrderHistory`` ("Get C2C Trade History", USER_DATA);
* ``GET /sapi/v1/account/apiRestrictions`` ("Get API Key Permission", USER_DATA).

Unknown fields are ignored; documented fields the ledger needs are required. The counterparty's
nickname is never parsed. Numbers arrive as strings or as JSON numbers parsed to ``Decimal``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ledger_sources import AdvertisementRole, C2COrder, OrderSide, OrderStatus
from app.domain.market import ExactDecimal

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class _Raw(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class RawC2COrder(_Raw):
    order_number: str = Field(alias="orderNumber")
    adv_no: str | None = Field(default=None, alias="advNo")
    trade_type: OrderSide = Field(alias="tradeType")
    asset: str
    fiat: str
    amount: ExactDecimal
    total_price: ExactDecimal = Field(alias="totalPrice")
    unit_price: ExactDecimal = Field(alias="unitPrice")
    order_status: OrderStatus = Field(alias="orderStatus")
    create_time: int = Field(alias="createTime", ge=0)
    commission: ExactDecimal = Decimal(0)
    pay_method_name: str | None = Field(default=None, alias="payMethodName")
    advertisement_role: AdvertisementRole | None = Field(default=None, alias="advertisementRole")

    def to_domain(self) -> C2COrder:
        return C2COrder(
            order_number=self.order_number,
            advertisement_number=self.adv_no or None,
            side=self.trade_type,
            asset=self.asset,
            fiat=self.fiat,
            quantity=self.amount,
            fiat_total=self.total_price,
            unit_price=self.unit_price,
            status=self.order_status,
            # Documented: "Order creation timestamp in milliseconds".
            created_at=_EPOCH + timedelta(milliseconds=self.create_time),
            commission=self.commission,
            payment_method=self.pay_method_name or None,
            advertisement_role=self.advertisement_role,
        )


class RawOrderHistory(_Raw):
    code: str
    message: str | None = None
    data: list[RawC2COrder] = Field(default_factory=list)
    total: int = Field(ge=0)
    success: bool


def raw_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value
