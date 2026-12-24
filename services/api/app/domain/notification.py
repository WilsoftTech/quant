"""Alert rules, delivery limits and message text (Phase 05, docs/decisions/0015). Pure: the
caller passes the time, and nothing here does I/O.

* **Rules** decide whether an opportunity is worth a message. Only an opportunity whose net
  profit passed the profitability gate (``NET_PROFITABLE``) can qualify. A gross-only cycle is
  never announced, because its costs are not verified.
* **Limits** keep delivery inside Telegram's published limits and the operator's hourly cap.
* **Messages** are plain text. They carry figures, rails and pseudonyms only, never nicknames
  or secrets, and every message from simulated data starts with ``[SIMULATION]``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from datetime import datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ingestion import AlertCondition, AlertSeverity
from app.domain.opportunity import Evaluation, Profitability
from app.domain.opportunity_lifecycle import OpportunityState, TrackedOpportunity
from app.domain.precision import financial_context, quantize
from app.domain.provider import DataMode

#: Percent digits shown, rounded down.
PERCENT_SCALE: Final = 2
#: Telegram accepts 1-4096 characters (docs/api/TELEGRAM_BOT_API.md §4); stay below.
MAX_MESSAGE_CHARS: Final = 4000
#: Characters of a 32-character advertiser pseudonym shown in a message.
PSEUDONYM_DISPLAY_CHARS: Final = 8
SIMULATION_PREFIX: Final = "[SIMULATION] "


class NotificationKind(StrEnum):
    OPPORTUNITY_NEW = "OPPORTUNITY_NEW"
    OPPORTUNITY_ENDED = "OPPORTUNITY_ENDED"
    PROVIDER_ALERT_OPENED = "PROVIDER_ALERT_OPENED"
    PROVIDER_ALERT_RESOLVED = "PROVIDER_ALERT_RESOLVED"
    DAILY_DIGEST = "DAILY_DIGEST"
    TEST = "TEST"


class DeliveryStatus(StrEnum):
    SENT = "SENT"
    SUPPRESSED = "SUPPRESSED"
    FAILED = "FAILED"


class SuppressionReason(StrEnum):
    # Rules (an opportunity that does not deserve a message)
    NOT_NET_PROFITABLE = "NOT_NET_PROFITABLE"
    BELOW_MIN_NET_RETURN = "BELOW_MIN_NET_RETURN"
    BELOW_MIN_NET_PROFIT = "BELOW_MIN_NET_PROFIT"
    BELOW_MIN_SIZE = "BELOW_MIN_SIZE"
    BELOW_MIN_MERCHANT_SCORE = "BELOW_MIN_MERCHANT_SCORE"
    RAIL_NOT_SELECTED = "RAIL_NOT_SELECTED"
    OPPORTUNITY_ALERTS_OFF = "OPPORTUNITY_ALERTS_OFF"
    PROVIDER_ALERTS_OFF = "PROVIDER_ALERTS_OFF"
    # Safety
    MOCK_IN_PRODUCTION = "MOCK_IN_PRODUCTION"
    # Delivery discipline
    QUIET_HOURS = "QUIET_HOURS"
    HOURLY_CAP = "HOURLY_CAP"
    QUEUE_FULL = "QUEUE_FULL"
    EXPIRED_IN_QUEUE = "EXPIRED_IN_QUEUE"
    #: An "ended" message whose "new" message was never delivered.
    NOT_ANNOUNCED = "NOT_ANNOUNCED"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AlertRules(_Frozen):
    """Operator rules in effect (from settings). Zero or empty means "no filter"."""

    opportunity_alerts: bool = True
    provider_alerts: bool = True
    #: Announce an opportunity only once a second evaluation confirms it (ACTIVE).
    require_confirmation: bool = True
    min_net_return_ratio: Decimal = Field(default=Decimal(0), ge=0, le=1)
    min_net_profit: Decimal = Field(default=Decimal(0), ge=0)
    #: Minimum fiat paid for the buy leg, in the pair's fiat currency.
    min_size: Decimal = Field(default=Decimal(0), ge=0)
    min_merchant_score: Decimal = Field(default=Decimal(0), ge=0, le=1)
    #: Payment rails both legs must use. Empty: every rail.
    rails: tuple[str, ...] = ()
    quiet_hours_start: time | None = None
    quiet_hours_end: time | None = None

    @property
    def trigger_state(self) -> OpportunityState:
        return OpportunityState.ACTIVE if self.require_confirmation else OpportunityState.DETECTED


class DeliveryLimits(_Frozen):
    #: Seconds between two messages (Telegram: at most one a second in one chat).
    min_interval_seconds: float = Field(default=3.0, ge=1.0)
    #: Messages a minute (Telegram's group limit, applied to every chat).
    max_per_minute: int = Field(default=20, ge=1, le=20)
    #: Operator cap on messages an hour. CRITICAL provider alerts and the digest are exempt.
    max_per_hour: int = Field(default=20, ge=1, le=1200)


# ----------------------------------------------------------------------------------------
# Rules
# ----------------------------------------------------------------------------------------


def opportunity_rule_failures(
    evaluation: Evaluation, rules: AlertRules
) -> tuple[SuppressionReason, ...]:
    """Why ``evaluation`` does not deserve a message. Empty: it passes every rule."""

    if not rules.opportunity_alerts:
        return (SuppressionReason.OPPORTUNITY_ALERTS_OFF,)
    net_return = evaluation.net_return_ratio
    net_profit = evaluation.net_profit
    if (
        evaluation.profitability is not Profitability.NET_PROFITABLE
        or not evaluation.gate.passed
        or net_return is None
        or net_profit is None
    ):
        # The gate blocks a net figure (unverified costs) or costs eat the spread.
        return (SuppressionReason.NOT_NET_PROFITABLE,)
    failures: list[SuppressionReason] = []
    if net_return < rules.min_net_return_ratio:
        failures.append(SuppressionReason.BELOW_MIN_NET_RETURN)
    if net_profit < rules.min_net_profit:
        failures.append(SuppressionReason.BELOW_MIN_NET_PROFIT)
    if evaluation.fiat_paid < rules.min_size:
        failures.append(SuppressionReason.BELOW_MIN_SIZE)
    weakest = min(evaluation.buy.counterparty.score, evaluation.sell.counterparty.score)
    if weakest < rules.min_merchant_score:
        failures.append(SuppressionReason.BELOW_MIN_MERCHANT_SCORE)
    if rules.rails and not set(evaluation.rail_pair) <= set(rules.rails):
        failures.append(SuppressionReason.RAIL_NOT_SELECTED)
    return tuple(failures)


def in_quiet_hours(rules: AlertRules, now: datetime, timezone: str) -> bool:
    """Whether ``now`` falls in the quiet window (local time; the window may span midnight)."""

    start, end = rules.quiet_hours_start, rules.quiet_hours_end
    if start is None or end is None or start == end:
        return False
    local = now.astimezone(ZoneInfo(timezone)).time().replace(tzinfo=None)
    if start < end:
        return start <= local < end
    return local >= start or local < end


# ----------------------------------------------------------------------------------------
# Delivery limits
# ----------------------------------------------------------------------------------------


def seconds_until_allowed(
    sent_at: Sequence[datetime], now: datetime, limits: DeliveryLimits
) -> float:
    """Seconds to wait before the next message respects the per-chat limits (0: send now)."""

    if not sent_at:
        return 0.0
    wait = limits.min_interval_seconds - (now - max(sent_at)).total_seconds()
    minute_ago = now - timedelta(minutes=1)
    recent = sorted(t for t in sent_at if t > minute_ago)
    if len(recent) >= limits.max_per_minute:
        # The oldest message of the window must leave it first.
        oldest = recent[len(recent) - limits.max_per_minute]
        wait = max(wait, (oldest + timedelta(minutes=1) - now).total_seconds())
    return max(0.0, wait)


def hourly_cap_reached(sent_at: Iterable[datetime], now: datetime, limits: DeliveryLimits) -> bool:
    hour_ago = now - timedelta(hours=1)
    return sum(1 for t in sent_at if t > hour_ago) >= limits.max_per_hour


def exempt_from_cap(kind: NotificationKind, severity: AlertSeverity | None) -> bool:
    """CRITICAL provider alerts, their recovery and the digest always go out (rate limits
    still apply), so a noisy hour can never hide an outage."""

    if kind in (NotificationKind.DAILY_DIGEST, NotificationKind.TEST):
        return True
    return kind in (
        NotificationKind.PROVIDER_ALERT_OPENED,
        NotificationKind.PROVIDER_ALERT_RESOLVED,
    ) and (severity is AlertSeverity.CRITICAL)


def retry_delay_seconds(attempt: int, retry_after: int | None, *, cap: float = 60.0) -> float:
    """Wait before retry ``attempt`` (1-based): Telegram's ``retry_after`` when given, else
    exponential backoff (2, 4, 8 ...). Both are capped."""

    if retry_after is not None:
        return float(min(max(retry_after, 1), 300))
    return float(min(cap, 2.0**attempt))


# ----------------------------------------------------------------------------------------
# Keys
# ----------------------------------------------------------------------------------------


def dedup_key(kind: NotificationKind, subject: str, qualifier: str = "") -> str:
    """One decision per (kind, subject, qualifier): one "new" and one "ended" message per
    opportunity, one per provider-alert transition, one digest a day."""

    return ":".join(part for part in (kind.value, subject, qualifier) if part)[:200]


def payload_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------------------------
# Message text
# ----------------------------------------------------------------------------------------


def _amount(value: Decimal, scale: int = 0) -> str:
    """Thousands-separated, rounded down: a message never overstates a figure."""

    with financial_context():
        return f"{quantize(value, scale, ROUND_FLOOR):,}"


def _percent(ratio: Decimal) -> str:
    with financial_context():
        return f"{quantize(ratio * 100, PERCENT_SCALE, ROUND_FLOOR)} %"


def _local(at: datetime, timezone: str) -> str:
    return at.astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M:%S %Z")


def _pseudonym(key: str) -> str:
    return key[:PSEUDONYM_DISPLAY_CHARS]


def _finish(lines: Iterable[str], data_mode: DataMode | None) -> str:
    text = "\n".join(lines)
    if data_mode is DataMode.MOCK:
        text = SIMULATION_PREFIX + text
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 1] + "…"
    return text


def opportunity_title(evaluation: Evaluation) -> str:
    buy, sell = evaluation.rail_pair
    return f"{evaluation.pair.symbol} {buy} → {sell}"


def opportunity_new_message(
    item: TrackedOpportunity, *, timezone: str, stale_after_seconds: int
) -> str:
    e = item.evaluation
    fiat = e.pair.fiat
    lines = [f"Opportunity: {opportunity_title(e)}"]
    lines.append(
        f"Buy {e.pair.asset} at {_amount(e.buy.ad.price, 2)} {fiat} on {e.buy.payment_method_id}"
        f" · sell at {_amount(e.sell.ad.price, 2)} {fiat} on {e.sell.payment_method_id}"
    )
    if e.net_return_ratio is not None and e.net_profit is not None:
        lines.append(
            f"Net return {_percent(e.net_return_ratio)} · net profit "
            f"{_amount(e.net_profit)} {fiat} (projected, verified costs)"
        )
    lines.append(
        f"Size {_amount(e.quantity, 2)} {e.pair.asset} · pay {_amount(e.fiat_paid)} {fiat}"
    )
    lines.append(
        f"Counterparties {_pseudonym(e.buy.ad.advertiser_key)} (score "
        f"{_amount(e.buy.counterparty.score, 2)}) / {_pseudonym(e.sell.ad.advertiser_key)} "
        f"(score {_amount(e.sell.counterparty.score, 2)})"
    )
    observed = min(e.buy.observed_at, e.sell.observed_at)
    lines.append(f"Data {e.data_mode.value}, observed {_local(observed, timezone)}")
    if e.data_mode is DataMode.LIVE:
        expires = observed + timedelta(seconds=stale_after_seconds)
        lines.append(f"Data goes stale at {_local(expires, timezone)}")
    if e.warnings:
        lines.append("Warnings: " + ", ".join(w.value for w in e.warnings))
    lines.append(f"ID {item.id}")
    lines.append("Information only. Nothing is traded automatically.")
    return _finish(lines, e.data_mode)


def opportunity_ended_message(item: TrackedOpportunity, *, timezone: str) -> str:
    e = item.evaluation
    ended = item.ended_at or item.last_evaluated_at
    minutes = max(0, int((ended - item.detected_at).total_seconds() // 60))
    lines = [
        f"Opportunity ended: {opportunity_title(e)}",
        f"State {item.state.value}"
        + (f" ({item.end_reason.value})" if item.end_reason is not None else ""),
        f"Open for {minutes} min, until {_local(ended, timezone)}",
        f"ID {item.id}",
    ]
    return _finish(lines, e.data_mode)


def provider_alert_message(
    condition: AlertCondition,
    *,
    provider_id: str,
    opened: bool,
    at: datetime,
    timezone: str,
    data_mode: DataMode | None,
) -> str:
    if opened:
        head = f"Alert ({condition.severity.value}): {condition.alert_type.value} on {provider_id}"
        lines = [head, condition.message, f"Opened {_local(at, timezone)}"]
    else:
        head = f"Resolved: {condition.alert_type.value} on {provider_id}"
        lines = [head, f"Resolved {_local(at, timezone)}"]
    return _finish(lines, data_mode)


class DigestFigures(_Frozen):
    """Decisions of the last 24 hours, for the daily digest."""

    since: datetime
    sent: int = Field(ge=0)
    failed: int = Field(ge=0)
    suppressed: dict[str, int] = Field(default_factory=dict)
    opportunities_announced: int = Field(ge=0)
    provider_alerts_opened: int = Field(ge=0)


def digest_message(
    figures: DigestFigures, *, now: datetime, timezone: str, data_mode: DataMode | None
) -> str:
    lines = [
        f"Daily digest, {_local(now, timezone)}",
        f"Last 24 h: {figures.sent} sent, {figures.failed} failed, "
        f"{sum(figures.suppressed.values())} suppressed",
        f"Opportunities announced: {figures.opportunities_announced}",
        f"Provider alerts opened: {figures.provider_alerts_opened}",
    ]
    if figures.suppressed:
        lines.append(
            "Suppressed: "
            + ", ".join(f"{reason} {count}" for reason, count in sorted(figures.suppressed.items()))
        )
    return _finish(lines, data_mode)


def digest_due(now: datetime, *, hour: int, timezone: str, last_digest_date: str | None) -> bool:
    """The digest goes out once a local day, at or after ``hour``."""

    local = now.astimezone(ZoneInfo(timezone))
    return local.hour >= hour and last_digest_date != local.date().isoformat()


def local_date(now: datetime, timezone: str) -> str:
    return now.astimezone(ZoneInfo(timezone)).date().isoformat()


class DeliveryRecord(_Frozen):
    """One decision, as stored in the audit log."""

    dedup_key: str = Field(min_length=1, max_length=200)
    channel: str = Field(min_length=1, max_length=16)
    kind: NotificationKind
    status: DeliveryStatus
    #: Suppression reason or our delivery error code (never the channel's free text).
    reason: str | None = Field(default=None, max_length=48)
    subject: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    data_mode: DataMode | None = None
    payload_sha256: str | None = None
    attempts: int = Field(default=0, ge=0)
    http_status: int | None = None
    decided_at: datetime
    sent_at: datetime | None = None
