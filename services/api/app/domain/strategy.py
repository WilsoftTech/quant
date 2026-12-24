"""Strategies and execution assumptions for paper trading and backtests (Phase 06).

A **strategy** states the operator's rules: which cycles to enter, how large, and how much capital
may be at work at once. It is versioned and immutable, like a tariff: a run names the exact version
(and its content hash) it used.

**Execution assumptions** describe the world the strategy meets: delays, failure probabilities and
their costs. They are parameters, never constants. Every run records the set it used, and the
sensitivity report sweeps them (docs/decisions/0016). Their defaults are conservative guesses, not
measurements, until Phase 07 reconciliation provides real execution data.

Nothing here performs I/O, and nothing here can place an order: everything a strategy produces is
simulated and labelled ``PAPER``.
"""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum
from typing import Final

from pydantic import Field, field_validator, model_validator

from app.domain.costs import CostModel, content_hash
from app.domain.currency import get_crypto_asset, get_fiat_currency
from app.domain.market import TradingPair
from app.domain.opportunity import Thresholds

#: Strategy keys: lower case, digits and dashes, like tariff keys.
STRATEGY_KEY_PATTERN: Final = r"^[a-z0-9][a-z0-9-]{1,79}$"
_RAIL: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ResultMode(StrEnum):
    """The label of every simulated result. Paper results are never market data and never mixed
    with real books (Phase 07)."""

    PAPER = "PAPER"


class RunKind(StrEnum):
    BACKTEST = "BACKTEST"  # replay of recorded snapshots
    PAPER = "PAPER"  # forward test on snapshots as they arrive


class Strategy(CostModel):
    """Entry, size and capital rules. Built on the Phase 03 evaluator and the profitability gate:
    a cycle can only be entered when the gate passed and its projected net figure clears the
    thresholds below."""

    key: str = Field(pattern=STRATEGY_KEY_PATTERN)
    description: str = Field(min_length=1, max_length=300)
    asset: str
    fiat: str
    provider_id: str = Field(default="binance", min_length=1, max_length=32)
    #: Rails the buy and the sell leg may use. Empty: every recorded rail.
    buy_rails: tuple[str, ...] = ()
    sell_rails: tuple[str, ...] = ()
    #: Entry thresholds on the gate's projection (strictly above the profit, at least the ratio).
    min_net_profit: Decimal = Field(default=Decimal(0), ge=0)
    min_net_return_ratio: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Merchant-score floor: the weaker counterparty must score at least this (0..1).
    min_counterparty_score: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Fiat that may be locked in open cycles at once.
    capital_limit: Decimal = Field(gt=0)
    max_open_cycles: int = Field(default=1, ge=1, le=50)
    #: Size rule: the most fiat one cycle may pay. None: the evaluator's size (ads, rails and the
    #: settlement profile's capital ceiling).
    max_trade_capital: Decimal | None = Field(default=None, gt=0)
    #: After a cycle on an opportunity ends, wait this long before entering it again.
    cooldown_seconds: int = Field(default=0, ge=0, le=86_400)

    @field_validator("asset")
    @classmethod
    def _asset(cls, value: str) -> str:
        return get_crypto_asset(value).code

    @field_validator("fiat")
    @classmethod
    def _fiat(cls, value: str) -> str:
        return get_fiat_currency(value).code

    @field_validator("buy_rails", "sell_rails")
    @classmethod
    def _rails(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("rails must not repeat")
        for rail in value:
            if not _RAIL.fullmatch(rail):
                raise ValueError(f"invalid payment-method identifier {rail!r}")
        return value

    @property
    def pair(self) -> TradingPair:
        return TradingPair(asset=self.asset, fiat=self.fiat)

    @property
    def thresholds(self) -> Thresholds:
        return Thresholds(
            min_net_profit=self.min_net_profit,
            min_net_return_ratio=self.min_net_return_ratio,
            min_counterparty_score=self.min_counterparty_score,
        )

    def allows(self, buy_rail: str, sell_rail: str) -> bool:
        return (not self.buy_rails or buy_rail in self.buy_rails) and (
            not self.sell_rails or sell_rail in self.sell_rails
        )


class StrategyVersion(CostModel):
    """One immutable, numbered version of a strategy."""

    version: int = Field(ge=1)
    content: Strategy
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _hash_matches(self) -> StrategyVersion:
        if content_hash(self.content) != self.content_sha256:
            raise ValueError("content_sha256 does not match the strategy")
        return self

    @property
    def label(self) -> str:
        return f"{self.content.key} v{self.version}"


def strategy_version(content: Strategy, version: int) -> StrategyVersion:
    return StrategyVersion(version=version, content=content, content_sha256=content_hash(content))


_Probability = Field(default=Decimal(0), ge=0, lt=1)


class ExecutionAssumptions(CostModel):
    """How execution is modelled. Every value is an assumption, recorded with each run.

    Timeline of one cycle (docs/decisions/0016): detected at ``t0``; the buy order is placed at
    ``t1 = t0 + detection_latency_seconds`` on the market as recorded at ``t1``; the asset is
    sold at ``t2 = t1 + buy_completion_seconds``, retried on later snapshots until
    ``max_hold_seconds`` after ``t2``; capital is released when the cycle's worst-case time
    (payment windows plus route time) has passed, later after a transfer failure.
    """

    detection_latency_seconds: int = Field(default=30, ge=0, le=3600)
    buy_completion_seconds: int = Field(default=600, ge=0, le=86_400)
    #: Capital lock-up of a cycle whose worst-case time is unknown.
    cycle_minutes_when_unknown: int = Field(default=60, ge=1, le=10_080)
    max_hold_seconds: int = Field(default=3600, ge=0, le=604_800)
    #: The buy counterparty cancels before payment: nothing is paid, capital waits for nothing.
    cancel_probability: Decimal = _Probability
    #: The payment window runs out after payment: the sending charge is lost, the payment is
    #: refunded after ``refund_delay_seconds``.
    timeout_probability: Decimal = _Probability
    refund_delay_seconds: int = Field(default=1800, ge=0, le=604_800)
    #: The buy ad has less than recorded. The fill is ``partial_fill_min_ratio`` to all of the
    #: size; the cycle is entered only if the smaller size still passes the gate and the rules.
    partial_fill_probability: Decimal = _Probability
    partial_fill_min_ratio: Decimal = Field(default=Decimal("0.5"), gt=0, le=1)
    #: Moving the proceeds fails and is repeated: capital stays locked longer, and the failed
    #: attempt costs ``transfer_failure_cost`` (fiat). Its real charge is UNKNOWN: set it.
    transfer_failure_probability: Decimal = _Probability
    transfer_failure_delay_seconds: int = Field(default=3600, ge=0, le=604_800)
    transfer_failure_cost: Decimal = Field(default=Decimal(0), ge=0)
    #: Stress only: an extra cost of this share of the capital required, on every filled cycle.
    cost_stress_ratio: Decimal = Field(default=Decimal(0), ge=0, lt=1)

    @classmethod
    def frictionless(cls) -> ExecutionAssumptions:
        """No delay, no failure, no stress: a backtest that must equal the Phase 03 evaluator."""

        return cls(detection_latency_seconds=0, buy_completion_seconds=0, max_hold_seconds=0)

    @classmethod
    def conservative(cls) -> ExecutionAssumptions:
        """The documented defaults (docs/decisions/0016 §Defaults). Guesses, not measurements."""

        return cls(
            cancel_probability=Decimal("0.05"),
            timeout_probability=Decimal("0.02"),
            partial_fill_probability=Decimal("0.10"),
            transfer_failure_probability=Decimal("0.02"),
        )

    @property
    def sha256(self) -> str:
        return content_hash(self)


#: Assumptions that are probabilities, swept together by the sensitivity report.
PROBABILITIES: Final = (
    "cancel_probability",
    "timeout_probability",
    "partial_fill_probability",
    "transfer_failure_probability",
)
