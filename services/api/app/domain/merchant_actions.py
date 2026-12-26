"""Merchant ad actions: exact prices, guardrails, the state machine and ad comparison (Phase 09).

Pure domain code (no I/O). ADR 0022 and AGENTS.md §3 bind it:

* the system never changes the price of an **online** ad: a reprice takes the ad offline,
  changes ``price`` only, reads it back, and publishes only after an exact comparison and a fresh
  guardrail check;
* every price is an exact ``Decimal`` parsed from a plain literal, never a float;
* a failed or uncertain step ends the action with the ad offline; nothing is retried.

The Binance ad-status numbers conflict between the P2P Skill's files (docs/api/
BINANCE_C2C_MERCHANT_ADS.md §5), so this module never assumes them: a :class:`StatusCodes` value
built from operator configuration maps them, and an unmapped number reads as ``UNKNOWN``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.market import ExactDecimal, TradeDirection
from app.domain.precision import financial_context

# --- exact prices ------------------------------------------------------------------------

_PRICE_LITERAL: Final = re.compile(r"^[0-9]{1,20}(\.[0-9]{1,18})?$")
BPS: Final = Decimal(10_000)


class PriceFormatError(ValueError):
    """A price that is not a plain, positive decimal literal."""


def parse_price(text: str) -> Decimal:
    """``"4310.50"`` → ``Decimal("4310.50")``. Exponents, signs, spaces and floats are refused."""

    if not isinstance(text, str):
        raise PriceFormatError("a price must be given as text, e.g. 4310.50")
    if not _PRICE_LITERAL.fullmatch(text):
        raise PriceFormatError("a price must be a plain decimal such as 4310.50")
    value = Decimal(text)
    if value <= 0:
        raise PriceFormatError("a price must be positive")
    return value


def decimal_places(value: Decimal) -> int:
    """Fractional digits as written: ``4300.00`` has 2, ``4300`` has 0 (never normalised)."""

    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        raise PriceFormatError("a price must be finite")
    return max(0, -exponent)


def same_price(a: Decimal, b: Decimal) -> bool:
    """Exact numeric equality (``4310.5 == 4310.50``); no tolerance, no rounding."""

    return a == b


def bps_between(value: Decimal, reference: Decimal) -> Decimal:
    """``(value - reference) / reference`` in basis points, signed, at full precision."""

    with financial_context():
        return (value - reference) / reference * BPS


# --- ads --------------------------------------------------------------------------------


class AdvertiserSide(StrEnum):
    """The merchant's own side on their ad (Binance ``tradeType`` from the advertiser's view)."""

    BUY = "BUY"
    SELL = "SELL"

    @property
    def market_direction(self) -> TradeDirection:
        """The market (user's view) in which this ad competes (feasibility report §4)."""

        return (
            TradeDirection.USER_BUYS_ASSET
            if self is AdvertiserSide.SELL
            else TradeDirection.USER_SELLS_ASSET
        )


class AdStatus(StrEnum):
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    UNKNOWN = "UNKNOWN"


class StatusCodes(BaseModel):
    """Binance ``advStatus`` numbers for Online and Offline, from the verified read check."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    online: int = Field(ge=0, le=99)
    offline: int = Field(ge=0, le=99)

    @model_validator(mode="after")
    def _distinct(self) -> StatusCodes:
        if self.online == self.offline:
            raise ValueError("the Online and Offline status codes must differ")
        return self

    def read(self, code: int | None) -> AdStatus:
        if code is None:
            return AdStatus.UNKNOWN
        if code == self.online:
            return AdStatus.ONLINE
        if code == self.offline:
            return AdStatus.OFFLINE
        return AdStatus.UNKNOWN

    def code(self, status: AdStatus) -> int:
        if status is AdStatus.ONLINE:
            return self.online
        if status is AdStatus.OFFLINE:
            return self.offline
        raise ValueError("UNKNOWN has no status code")


#: Fields Binance changes while an ad trades; they are never compared and never resent.
VOLATILE_FIELDS: Final = frozenset({"advStatus", "surplusAmount", "tradableQuantity"})
#: Documented request fields of ads/post and ads/update (agent-sapi-api.md), besides advNo.
#: The update body copies exactly these from a fresh read; ``price`` is the only one changed.
UPDATE_FIELDS: Final = (
    "classify",
    "tradeType",
    "asset",
    "fiatUnit",
    "priceType",
    "priceFloatingRatio",
    "rateFloatingRatio",
    "price",
    "initAmount",
    "maxSingleTransAmount",
    "minSingleTransAmount",
    "buyerKycLimit",
    "buyerRegDaysLimit",
    "buyerBtcPositionLimit",
    "remarks",
    "autoReplyMsg",
    "payTimeLimit",
    "tradeMethods",
    "takerAdditionalKycRequired",
    "launchCountry",
)
#: ``priceType`` of a fixed-price ad (documented: 1 Fixed, 2 Floating).
FIXED_PRICE_TYPE: Final = 1


class AdRead(BaseModel):
    """One read of the operator's own ad, with the raw object kept for comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    adv_no: str = Field(min_length=1, max_length=64, pattern=r"^[0-9A-Za-z_-]+$")
    side: AdvertiserSide
    asset: str = Field(min_length=1, max_length=10)
    fiat: str = Field(min_length=3, max_length=3)
    price_type: int
    price: ExactDecimal = Field(gt=0)
    status_code: int | None
    payment_methods: tuple[str, ...]
    raw: dict[str, Any]

    def status(self, codes: StatusCodes) -> AdStatus:
        return codes.read(self.status_code)

    def stable_fields(self, *, include_price: bool) -> dict[str, Any]:
        """Every field but the volatile ones (and ``price`` unless asked)."""

        skip = VOLATILE_FIELDS if include_price else VOLATILE_FIELDS | {"price"}
        return {k: v for k, v in self.raw.items() if k not in skip}

    def fingerprint(self, *, include_price: bool = True) -> str:
        return canonical_sha256(self.stable_fields(include_price=include_price))


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no spaces, decimals as their exact strings."""

    def default(item: object) -> str:
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(f"not serialisable: {type(item).__name__}")

    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=default)


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class AdChangeError(ValueError):
    """The ad cannot be repriced as asked (not fixed-price, a field missing, ...)."""


def build_reprice_body(ad: AdRead, new_price: Decimal) -> dict[str, Any]:
    """The full ``ads/update`` body: the fresh read's documented fields, ``price`` replaced.

    Binance validates the complete ad (a partial body fails with -9000), so every documented
    field the read returned is resent unchanged. Nothing else changes; ``advStatus`` is never
    part of a reprice.
    """

    if ad.price_type != FIXED_PRICE_TYPE:
        raise AdChangeError("only fixed-price ads can be repriced (floating prices: ADR 0022)")
    body: dict[str, Any] = {"advNo": ad.adv_no}
    for name in UPDATE_FIELDS:
        if name in ad.raw:
            body[name] = ad.raw[name]
    if "price" not in body:
        raise AdChangeError("the ad read has no price field")
    # Keep the type Binance used (string or number); the value is the exact Decimal.
    body["price"] = str(new_price) if isinstance(ad.raw["price"], str) else new_price
    return body


def body_changes(ad: AdRead, body: Mapping[str, Any]) -> set[str]:
    """Names of the body fields whose value differs from the read (must be exactly {price})."""

    changed = {
        name
        for name, value in body.items()
        if name != "advNo" and canonical_json(ad.raw.get(name)) != canonical_json(value)
    }
    if body.get("advNo") != ad.adv_no:
        changed.add("advNo")
    return changed


# --- market reference and guardrails --------------------------------------------------------


class MarketReference(BaseModel):
    """The best competing price, from one stored LIVE snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: int
    direction: TradeDirection
    payment_method_id: str
    asset: str
    fiat: str
    best_price: ExactDecimal = Field(gt=0)
    observed_at: datetime
    data_mode: str


class PriceLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_deviation_bps: ExactDecimal = Field(gt=0, le=500)
    max_undercut_bps: ExactDecimal = Field(ge=0, le=100)
    max_step_bps: ExactDecimal = Field(gt=0, le=300)
    max_age: timedelta


class Guardrail(StrEnum):
    REFERENCE_MISSING = "REFERENCE_MISSING"
    REFERENCE_NOT_LIVE = "REFERENCE_NOT_LIVE"
    REFERENCE_STALE = "REFERENCE_STALE"
    REFERENCE_MISMATCH = "REFERENCE_MISMATCH"
    OUTSIDE_BAND = "OUTSIDE_BAND"
    UNDERCUT = "UNDERCUT"
    STEP_TOO_LARGE = "STEP_TOO_LARGE"
    TOO_PRECISE = "TOO_PRECISE"
    NOT_FIXED_PRICE = "NOT_FIXED_PRICE"
    UNCHANGED = "UNCHANGED"
    PAYMENT_METHOD_NOT_ON_AD = "PAYMENT_METHOD_NOT_ON_AD"


class GuardrailResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    failures: tuple[Guardrail, ...]
    deviation_bps: ExactDecimal | None
    step_bps: ExactDecimal | None
    reference_price: ExactDecimal | None
    reference_age_seconds: int | None

    @property
    def passed(self) -> bool:
        return not self.failures

    def summary(self) -> dict[str, Any]:
        return {
            "failures": [f.value for f in self.failures],
            "deviation_bps": None if self.deviation_bps is None else str(self.deviation_bps),
            "step_bps": None if self.step_bps is None else str(self.step_bps),
            "reference_price": None if self.reference_price is None else str(self.reference_price),
            "reference_age_seconds": self.reference_age_seconds,
        }


def check_price(
    *,
    ad: AdRead,
    current_price: Decimal,
    new_price: Decimal,
    payment_method_id: str,
    reference: MarketReference | None,
    limits: PriceLimits,
    now: datetime,
) -> GuardrailResult:
    """Every guardrail of ADR 0022 §4 for ``new_price`` on ``ad``; all failures are listed.

    "Undercut" means better for counterparties than the reference: lower on an ad where the
    merchant sells the asset, higher on an ad where the merchant buys it.
    """

    failures: list[Guardrail] = []
    if ad.price_type != FIXED_PRICE_TYPE:
        failures.append(Guardrail.NOT_FIXED_PRICE)
    if payment_method_id not in ad.payment_methods:
        failures.append(Guardrail.PAYMENT_METHOD_NOT_ON_AD)
    if same_price(new_price, current_price):
        failures.append(Guardrail.UNCHANGED)
    if decimal_places(new_price) > decimal_places(current_price):
        failures.append(Guardrail.TOO_PRECISE)
    step = bps_between(new_price, current_price)
    with financial_context():
        if abs(step) > limits.max_step_bps:
            failures.append(Guardrail.STEP_TOO_LARGE)

    deviation: Decimal | None = None
    age: int | None = None
    if reference is None:
        failures.append(Guardrail.REFERENCE_MISSING)
    else:
        age_delta = now - reference.observed_at
        age = int(age_delta.total_seconds() // 1)
        if reference.data_mode != "LIVE":
            failures.append(Guardrail.REFERENCE_NOT_LIVE)
        if age_delta > limits.max_age or age_delta < timedelta(seconds=-5):
            failures.append(Guardrail.REFERENCE_STALE)
        if (
            reference.direction is not ad.side.market_direction
            or reference.payment_method_id != payment_method_id
            or reference.asset != ad.asset
            or reference.fiat != ad.fiat
        ):
            failures.append(Guardrail.REFERENCE_MISMATCH)
        deviation = bps_between(new_price, reference.best_price)
        with financial_context():
            if abs(deviation) > limits.max_deviation_bps:
                failures.append(Guardrail.OUTSIDE_BAND)
            undercut = -deviation if ad.side is AdvertiserSide.SELL else deviation
            if undercut > limits.max_undercut_bps:
                failures.append(Guardrail.UNDERCUT)
    return GuardrailResult(
        failures=tuple(dict.fromkeys(failures)),
        deviation_bps=deviation,
        step_bps=step,
        reference_price=None if reference is None else reference.best_price,
        reference_age_seconds=age,
    )


# --- the action state machine ---------------------------------------------------------------


class ActionKind(StrEnum):
    #: Take the ad offline (if online), change its price, verify, publish if it was online.
    REPRICE = "REPRICE"
    #: Emergency containment: take one ad offline. Never changes a price, never publishes.
    GO_OFFLINE = "GO_OFFLINE"


class ActionState(StrEnum):
    PROPOSED = "PROPOSED"
    CONFIRMED = "CONFIRMED"
    TAKING_OFFLINE = "TAKING_OFFLINE"
    REPRICING = "REPRICING"
    VERIFYING = "VERIFYING"
    PUBLISHING = "PUBLISHING"
    CHECKING = "CHECKING"
    FAILSAFE = "FAILSAFE"
    # terminal
    PUBLISHED = "PUBLISHED"
    REPRICED_OFFLINE = "REPRICED_OFFLINE"
    OFFLINE_DONE = "OFFLINE_DONE"
    DRY_RUN_DONE = "DRY_RUN_DONE"
    HELD_OFFLINE = "HELD_OFFLINE"
    FAILSAFE_OFFLINE = "FAILSAFE_OFFLINE"
    FAILSAFE_FAILED = "FAILSAFE_FAILED"
    #: A pre-send check failed: nothing was sent, the ad is as it was.
    ABORTED = "ABORTED"
    #: Binance refused a write (or it never left the host): that write was not executed.
    REJECTED = "REJECTED"
    #: A write may or may not have been executed. Never resent; the operator resolves it.
    UNKNOWN = "UNKNOWN"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    RESOLVED = "RESOLVED"


IN_FLIGHT: Final = frozenset(
    {
        ActionState.CONFIRMED,
        ActionState.TAKING_OFFLINE,
        ActionState.REPRICING,
        ActionState.VERIFYING,
        ActionState.PUBLISHING,
        ActionState.CHECKING,
        ActionState.FAILSAFE,
    }
)
#: Outcomes the operator must check in the Binance app and close with ``resolve``. While one
#: is open for an ad, no new action on that ad can be proposed.
NEEDS_RESOLUTION: Final = frozenset(
    {ActionState.UNKNOWN, ActionState.FAILSAFE_FAILED, ActionState.FAILSAFE_OFFLINE}
)
#: States in which an action blocks another one on the same ad.
OPEN_STATES: Final = frozenset({ActionState.PROPOSED}) | IN_FLIGHT | NEEDS_RESOLUTION

_ENDINGS: Final = frozenset(
    {ActionState.REJECTED, ActionState.UNKNOWN, ActionState.HELD_OFFLINE, ActionState.FAILSAFE}
)
TRANSITIONS: Final[Mapping[ActionState, frozenset[ActionState]]] = {
    ActionState.PROPOSED: frozenset(
        {ActionState.CONFIRMED, ActionState.EXPIRED, ActionState.CANCELLED}
    ),
    # Before any write: run, refuse (ABORTED: nothing sent), or finish without a write.
    ActionState.CONFIRMED: frozenset(
        {
            ActionState.TAKING_OFFLINE,
            ActionState.REPRICING,
            ActionState.DRY_RUN_DONE,
            ActionState.OFFLINE_DONE,
            ActionState.ABORTED,
        }
    ),
    ActionState.TAKING_OFFLINE: frozenset(
        {ActionState.REPRICING, ActionState.OFFLINE_DONE} | _ENDINGS
    ),
    ActionState.REPRICING: frozenset({ActionState.VERIFYING} | _ENDINGS),
    ActionState.VERIFYING: frozenset(
        {ActionState.PUBLISHING, ActionState.REPRICED_OFFLINE} | _ENDINGS
    ),
    ActionState.PUBLISHING: frozenset({ActionState.CHECKING} | _ENDINGS),
    # UNKNOWN from CHECKING only through ``recover`` (a run that died while checking).
    ActionState.CHECKING: frozenset(
        {ActionState.PUBLISHED, ActionState.FAILSAFE, ActionState.UNKNOWN}
    ),
    ActionState.FAILSAFE: frozenset({ActionState.FAILSAFE_OFFLINE, ActionState.FAILSAFE_FAILED}),
    ActionState.UNKNOWN: frozenset({ActionState.RESOLVED}),
    ActionState.FAILSAFE_OFFLINE: frozenset({ActionState.RESOLVED}),
    ActionState.FAILSAFE_FAILED: frozenset({ActionState.RESOLVED}),
}


class TransitionError(RuntimeError):
    """A state change the machine does not allow (or that another process already made)."""


def ensure_transition(current: ActionState, target: ActionState) -> None:
    if target not in TRANSITIONS.get(current, frozenset()):
        raise TransitionError(f"{current.value} → {target.value} is not allowed")


# --- the merchant key -----------------------------------------------------------------------

#: Flags that must be off on the merchant key whatever else is configured.
FORBIDDEN_KEY_FLAGS: Final = frozenset(
    {
        "enableWithdrawals",
        "enableInternalTransfer",
        "permitsUniversalTransfer",
        "enableMargin",
        "enableFutures",
        "enableVanillaOptions",
        "enableSpotAndMarginTrading",
        "enablePortfolioMarginTrading",
        "enableFixApiTrade",
    }
)
_READ_FLAGS: Final = frozenset({"enableReading", "enableFixReadOnly"})


def merchant_key_problems(
    flags: Mapping[str, bool], *, ip_restricted: bool, write_flag: str | None
) -> tuple[str, ...]:
    """Why the merchant key must not be used; empty only for a minimal, IP-restricted key.

    ``write_flag`` is the permission Binance names for ad writes (UNKNOWN until a real key shows
    it). Without it, any flag beyond reading is refused, so the check fails closed.
    """

    allowed = _READ_FLAGS | ({write_flag} if write_flag else set())
    found = [
        f"{name} is enabled"
        for name, value in sorted(flags.items())
        if value and (name in FORBIDDEN_KEY_FLAGS or name not in allowed)
    ]
    if not flags.get("enableReading", False):
        found.append("enableReading is not enabled")
    if not ip_restricted:
        found.append("the key is not restricted to trusted IP addresses")
    return tuple(found)
