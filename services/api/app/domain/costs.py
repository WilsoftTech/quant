"""Cost model for P2P arbitrage cycles (Phase 03, docs/decisions/0009).

A :class:`CostProfile` describes every cost the operator knows about: Binance P2P fees, the
charges of each payment rail (mobile money, bank) for sending and receiving fiat, transfers
between rails, per-transaction rail limits and settlement times.

**Unknown is explicit.** A cost that the profile does not state is ``None`` (UNKNOWN), never
zero. The opportunity engine refuses to call a cycle net profitable while any cost it needs is
unknown; such cycles are reported as *gross only*. An operator states "this costs nothing" by
writing ``"0"``.

Nothing here reads files. ``app/services/opportunities/cost_profile.py`` loads and validates
the operator's TOML file into these models. No real tariff is hard-coded anywhere in the code.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.market import AssetCode, FiatCode, NonNegativeDecimal, PositiveDecimal
from app.domain.precision import financial_context

#: Marker the operator writes (or that is implied by omission) for a cost nobody has verified.
UNKNOWN: Final = "UNKNOWN"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FeeTier(_Frozen):
    """A fixed fee for amounts up to and including ``up_to`` (fiat)."""

    up_to: PositiveDecimal
    fixed: NonNegativeDecimal


class FeeSchedule(_Frozen):
    """A fee on a fiat amount: ``tier fixed + fixed + ratio * amount``, clamped to [min, max].

    ``tiers`` model banded tariffs (typical for mobile money). They must be ordered by
    ``up_to``. An amount above the last tier has no published tariff: :meth:`fee_for` returns
    ``None`` (unknown) for it rather than guessing.
    """

    fixed: NonNegativeDecimal = Decimal(0)
    ratio: NonNegativeDecimal = Field(default=Decimal(0), lt=1)
    minimum: NonNegativeDecimal | None = None
    maximum: NonNegativeDecimal | None = None
    tiers: tuple[FeeTier, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> FeeSchedule:
        bounds = [tier.up_to for tier in self.tiers]
        if bounds != sorted(bounds) or len(set(bounds)) != len(bounds):
            raise ValueError("fee tiers must be strictly ordered by up_to")
        if self.minimum is not None and self.maximum is not None and self.maximum < self.minimum:
            raise ValueError("fee maximum must be >= minimum")
        return self

    def fee_for(self, amount: Decimal) -> Decimal | None:
        """Unrounded fee for ``amount`` (fiat), or ``None`` when no tariff covers it."""

        if amount < 0:
            raise ValueError("amount must be >= 0")
        tier_fee = Decimal(0)
        if self.tiers:
            tier = next((t for t in self.tiers if amount <= t.up_to), None)
            if tier is None:
                return None
            tier_fee = tier.fixed
        with financial_context():
            fee = tier_fee + self.fixed + self.ratio * amount
            if self.minimum is not None:
                fee = max(fee, self.minimum)
            if self.maximum is not None:
                fee = min(fee, self.maximum)
        return fee


#: A fee schedule, or ``None`` when the cost is UNKNOWN.
MaybeFee = FeeSchedule | None


class RailCosts(_Frozen):
    """Costs and limits of one payment rail (a provider payment-method identifier)."""

    #: Charged to the user for sending fiat on this rail (paying an advertiser).
    send_fee: MaybeFee = None
    #: Charged to the user for receiving fiat on this rail (being paid by an advertiser).
    receive_fee: MaybeFee = None
    #: Largest single payment the user can send / receive on this rail (fiat). None: unknown.
    max_send_per_transaction: PositiveDecimal | None = None
    max_receive_per_transaction: PositiveDecimal | None = None
    #: Typical time until a payment on this rail is final. None: unknown.
    settlement_minutes: int | None = Field(default=None, ge=0, le=10_080)


class RailTransfer(_Frozen):
    """Moving the user's own fiat from one rail to another (e.g. Airtel Money → MTN MoMo)."""

    from_rail: str = Field(min_length=1, max_length=64)
    to_rail: str = Field(min_length=1, max_length=64)
    fee: MaybeFee = None
    minutes: int | None = Field(default=None, ge=0, le=10_080)

    @model_validator(mode="after")
    def _different(self) -> RailTransfer:
        if self.from_rail == self.to_rail:
            raise ValueError("a transfer connects two different rails")
        return self


class BinanceP2PFees(_Frozen):
    """P2P fees charged to the user as a taker, as a ratio of the traded asset quantity."""

    buy_taker_fee_ratio: NonNegativeDecimal | None = Field(default=None, lt=1)
    sell_taker_fee_ratio: NonNegativeDecimal | None = Field(default=None, lt=1)


class CostProfile(_Frozen):
    """The operator's cost assumptions, versioned and sourced."""

    version: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=500)
    as_of: date
    asset: AssetCode
    fiat: FiatCode
    #: Upper bound on fiat paid for the asset in one cycle. None: only ads and rails bound it.
    capital_ceiling: PositiveDecimal | None = None
    p2p_fees: BinanceP2PFees = BinanceP2PFees()
    rails: dict[str, RailCosts] = Field(default_factory=dict)
    transfers: tuple[RailTransfer, ...] = ()
    #: SHA-256 of the file the profile was loaded from (set by the loader).
    content_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("rails")
    @classmethod
    def _rail_ids(cls, value: dict[str, RailCosts]) -> dict[str, RailCosts]:
        for rail in value:
            if not rail or len(rail) > 64:
                raise ValueError(f"invalid rail identifier {rail!r}")
        return value

    @model_validator(mode="after")
    def _unique_transfers(self) -> CostProfile:
        routes = [(t.from_rail, t.to_rail) for t in self.transfers]
        if len(set(routes)) != len(routes):
            raise ValueError("each (from_rail, to_rail) transfer may be listed only once")
        return self

    def rail(self, rail_id: str) -> RailCosts:
        """Costs of a rail; a rail the profile does not mention has only unknown costs."""

        return self.rails.get(rail_id, RailCosts())

    def transfer(self, from_rail: str, to_rail: str) -> RailTransfer | None:
        return next(
            (t for t in self.transfers if t.from_rail == from_rail and t.to_rail == to_rail),
            None,
        )

    def unknown_items(self, rails: tuple[str, ...]) -> list[str]:
        """Human-readable list of costs that are still UNKNOWN for the given rails."""

        missing: list[str] = []
        if self.p2p_fees.buy_taker_fee_ratio is None:
            missing.append("p2p_fees.buy_taker_fee_ratio")
        if self.p2p_fees.sell_taker_fee_ratio is None:
            missing.append("p2p_fees.sell_taker_fee_ratio")
        for rail_id in rails:
            costs = self.rail(rail_id)
            if costs.send_fee is None:
                missing.append(f"rails.{rail_id}.send_fee")
            if costs.receive_fee is None:
                missing.append(f"rails.{rail_id}.receive_fee")
        for source in rails:
            for target in rails:
                if source != target:
                    route = self.transfer(source, target)
                    if route is None or route.fee is None:
                        missing.append(f"transfers.{source}->{target}.fee")
        return missing


def parse_unknown(value: Any) -> Any:
    """Map the ``"UNKNOWN"`` marker (any case) to ``None``; leave other values untouched."""

    if isinstance(value, str) and value.strip().upper() == UNKNOWN:
        return None
    return value
