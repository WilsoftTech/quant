"""Phase 05 alert rules, limits and message text (pure). Every figure is fictitious."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.domain.ingestion import AlertSeverity
from app.domain.notification import (
    MAX_MESSAGE_CHARS,
    SIMULATION_PREFIX,
    AlertRules,
    DeliveryLimits,
    NotificationKind,
    SuppressionReason,
    dedup_key,
    digest_due,
    exempt_from_cap,
    hourly_cap_reached,
    in_quiet_hours,
    opportunity_ended_message,
    opportunity_new_message,
    opportunity_rule_failures,
    provider_alert_message,
    retry_delay_seconds,
    seconds_until_allowed,
)
from app.domain.opportunity import Profitability
from app.domain.provider import DataMode
from tests.cost_helpers import AIRTEL, MTN, T0
from tests.notification_helpers import BUY_KEY, SELL_KEY, condition, ended, evaluation, tracked

D = Decimal
TZ = "Africa/Kampala"  # UTC+3: T0 (12:00 UTC) is 15:00 local


# --- rules -------------------------------------------------------------------------------


def test_a_verified_net_profitable_opportunity_passes_the_default_rules() -> None:
    e = evaluation()
    assert e.profitability is Profitability.NET_PROFITABLE
    assert opportunity_rule_failures(e, AlertRules()) == ()


@pytest.mark.parametrize("mode", [DataMode.LIVE, DataMode.MOCK])
def test_gross_only_is_never_announced(mode: DataMode) -> None:
    """Unverified costs (the tariff gate) or simulated data: no net figure, no message."""

    e = evaluation(verified=False, data_mode=mode)
    assert e.profitability is Profitability.GROSS_ONLY
    lenient = AlertRules(min_net_return_ratio=D(0), min_net_profit=D(0))
    assert opportunity_rule_failures(e, lenient) == (SuppressionReason.NOT_NET_PROFITABLE,)


@pytest.mark.parametrize(
    ("rules", "reason"),
    [
        (AlertRules(min_net_return_ratio=D("0.02")), SuppressionReason.BELOW_MIN_NET_RETURN),
        (AlertRules(min_net_profit=D("7801")), SuppressionReason.BELOW_MIN_NET_PROFIT),
        (AlertRules(min_size=D("740001")), SuppressionReason.BELOW_MIN_SIZE),
        (AlertRules(min_merchant_score=D("0.999")), SuppressionReason.BELOW_MIN_MERCHANT_SCORE),
        (AlertRules(rails=(AIRTEL,)), SuppressionReason.RAIL_NOT_SELECTED),
        (AlertRules(opportunity_alerts=False), SuppressionReason.OPPORTUNITY_ALERTS_OFF),
    ],
)
def test_each_rule_can_suppress(rules: AlertRules, reason: SuppressionReason) -> None:
    assert reason in opportunity_rule_failures(evaluation(), rules)


def test_rules_at_their_exact_threshold_pass() -> None:
    e = evaluation()
    assert e.net_profit == D("7800")
    rules = AlertRules(
        min_net_profit=D("7800"),
        min_size=D("740000"),
        min_net_return_ratio=e.net_return_ratio or D(0),
        rails=(MTN, AIRTEL),
    )
    assert opportunity_rule_failures(e, rules) == ()


def test_rails_rule_needs_both_legs_on_selected_rails() -> None:
    e = evaluation()  # MTN -> MTN
    assert opportunity_rule_failures(e, AlertRules(rails=(MTN,))) == ()
    assert opportunity_rule_failures(e, AlertRules(rails=(AIRTEL, "BANK"))) == (
        SuppressionReason.RAIL_NOT_SELECTED,
    )


def test_trigger_state_follows_the_confirmation_rule() -> None:
    assert AlertRules().trigger_state.value == "ACTIVE"
    assert AlertRules(require_confirmation=False).trigger_state.value == "DETECTED"


# --- quiet hours -------------------------------------------------------------------------


def _local(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 20, hour, minute, tzinfo=UTC) - timedelta(hours=3)


def test_quiet_hours_spanning_midnight_in_local_time() -> None:
    rules = AlertRules(quiet_hours_start=time(22, 0), quiet_hours_end=time(6, 30))
    assert in_quiet_hours(rules, _local(23), TZ)
    assert in_quiet_hours(rules, _local(3), TZ)
    assert in_quiet_hours(rules, _local(6, 29), TZ)
    assert not in_quiet_hours(rules, _local(6, 30), TZ)
    assert not in_quiet_hours(rules, _local(12), TZ)
    assert in_quiet_hours(rules, _local(22), TZ)


def test_quiet_hours_within_one_day_and_unset() -> None:
    rules = AlertRules(quiet_hours_start=time(13, 0), quiet_hours_end=time(14, 0))
    assert in_quiet_hours(rules, _local(13, 30), TZ)
    assert not in_quiet_hours(rules, _local(14), TZ)
    assert not in_quiet_hours(AlertRules(), _local(3), TZ)
    same = AlertRules(quiet_hours_start=time(1, 0), quiet_hours_end=time(1, 0))
    assert not in_quiet_hours(same, _local(1), TZ)


# --- delivery limits ---------------------------------------------------------------------


def test_min_interval_between_messages() -> None:
    limits = DeliveryLimits(min_interval_seconds=3)
    assert seconds_until_allowed([], T0, limits) == 0
    assert seconds_until_allowed([T0], T0 + timedelta(seconds=1), limits) == 2
    assert seconds_until_allowed([T0], T0 + timedelta(seconds=5), limits) == 0


def test_per_minute_window_waits_for_the_oldest_message_to_leave() -> None:
    limits = DeliveryLimits(min_interval_seconds=1, max_per_minute=3)
    sent = [T0, T0 + timedelta(seconds=10), T0 + timedelta(seconds=20)]
    now = T0 + timedelta(seconds=30)
    assert seconds_until_allowed(sent, now, limits) == 30  # until T0 leaves the minute


def test_hourly_cap_and_its_exemptions() -> None:
    limits = DeliveryLimits(max_per_hour=2)
    sent = [T0, T0 + timedelta(minutes=1)]
    assert hourly_cap_reached(sent, T0 + timedelta(minutes=2), limits)
    assert not hourly_cap_reached(sent, T0 + timedelta(minutes=61), limits)
    assert exempt_from_cap(NotificationKind.PROVIDER_ALERT_OPENED, AlertSeverity.CRITICAL)
    assert exempt_from_cap(NotificationKind.DAILY_DIGEST, None)
    assert not exempt_from_cap(NotificationKind.PROVIDER_ALERT_OPENED, AlertSeverity.WARNING)
    assert not exempt_from_cap(NotificationKind.OPPORTUNITY_NEW, None)


def test_limits_never_exceed_telegrams_published_ones() -> None:
    with pytest.raises(ValueError):
        DeliveryLimits(min_interval_seconds=0.5)  # Telegram: about one a second per chat
    with pytest.raises(ValueError):
        DeliveryLimits(max_per_minute=21)  # Telegram: 20 a minute in a group


def test_retry_delay_uses_retry_after_then_backoff() -> None:
    assert retry_delay_seconds(1, 7) == 7
    assert retry_delay_seconds(1, 10_000) == 300
    assert [retry_delay_seconds(n, None) for n in (1, 2, 3)] == [2, 4, 8]
    assert retry_delay_seconds(10, None) == 60


def test_dedup_keys_separate_kinds_subjects_and_days() -> None:
    a = dedup_key(NotificationKind.OPPORTUNITY_NEW, "id-1")
    b = dedup_key(NotificationKind.OPPORTUNITY_ENDED, "id-1")
    assert a != b
    assert a == dedup_key(NotificationKind.OPPORTUNITY_NEW, "id-1")
    assert len(dedup_key(NotificationKind.TEST, "x" * 500)) == 200


def test_digest_is_due_once_a_local_day_after_its_hour() -> None:
    assert not digest_due(_local(7, 59), hour=8, timezone=TZ, last_digest_date=None)
    assert digest_due(_local(8), hour=8, timezone=TZ, last_digest_date=None)
    assert not digest_due(_local(9), hour=8, timezone=TZ, last_digest_date="2026-12-20")
    assert digest_due(_local(9), hour=8, timezone=TZ, last_digest_date="2026-12-19")


# --- messages ----------------------------------------------------------------------------


def test_new_message_content() -> None:
    text = opportunity_new_message(tracked(), timezone=TZ, stale_after_seconds=180)
    assert text.startswith("Opportunity: USDT/UGX MTNMobileMoney → MTNMobileMoney")
    assert "Net return 1.04 %" in text  # 7,800 / 744,200 = 1.048 %, rounded down
    assert "net profit 7,800 UGX" in text
    assert "pay 740,000 UGX" in text
    assert "Data LIVE, observed 2026-12-20 15:00:00 EAT" in text
    assert "Data goes stale at 2026-12-20 15:03:00 EAT" in text
    assert "Nothing is traded automatically" in text
    assert "ID 00000000-0000-4000-8000-000000000001" in text


def test_messages_show_short_pseudonyms_only() -> None:
    text = opportunity_new_message(tracked(), timezone=TZ, stale_after_seconds=180)
    assert BUY_KEY[:8] in text
    assert SELL_KEY[:8] in text
    assert BUY_KEY not in text
    assert SELL_KEY not in text


def test_simulated_messages_are_labelled() -> None:
    item = tracked(verified=False, data_mode=DataMode.MOCK)
    assert opportunity_new_message(item, timezone=TZ, stale_after_seconds=180).startswith(
        SIMULATION_PREFIX
    )
    assert opportunity_ended_message(ended(item), timezone=TZ).startswith(SIMULATION_PREFIX)
    mock = provider_alert_message(
        condition(), provider_id="mock", opened=True, at=T0, timezone=TZ, data_mode=DataMode.MOCK
    )
    live = provider_alert_message(
        condition(), provider_id="binance", opened=True, at=T0, timezone=TZ, data_mode=DataMode.LIVE
    )
    assert mock.startswith(SIMULATION_PREFIX)
    assert not live.startswith(SIMULATION_PREFIX)
    assert "Alert (CRITICAL): PROVIDER_UNAVAILABLE on binance" in live


def test_ended_message() -> None:
    text = opportunity_ended_message(ended(tracked(), minutes=4), timezone=TZ)
    assert "Opportunity ended" in text
    assert "EXPIRED (AD_GONE)" in text
    assert "4 min" in text


def test_messages_stay_under_telegrams_length_limit() -> None:
    long = condition().model_copy(update={"message": "x" * 500})
    text = provider_alert_message(
        long, provider_id="p" * 5000, opened=True, at=T0, timezone=TZ, data_mode=None
    )
    assert len(text) <= MAX_MESSAGE_CHARS < 4096
