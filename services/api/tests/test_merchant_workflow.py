"""Phase 09: the offline-first workflow against a fake Binance account (mock only).

Every test also checks the central guarantee: the ad is never online at a price other than its
original price, or the exact confirmed price after it was read back and re-checked.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.domain.merchant_actions import ActionKind, ActionState
from app.providers.binance_merchant.provider import WriteResult
from app.services.merchant.workflow import Credentials, MerchantActionError
from tests.merchant_helpers import (
    ADV_NO,
    CODES,
    OPERATOR,
    PASSPHRASE,
    FakeBinance,
    Harness,
    ad_raw,
    config,
    harness,
    reference,
)

pytestmark = pytest.mark.anyio

ORIGINAL = "3700.00"
NEW = "3710.00"


def assert_never_wrong_online(h: Harness, confirmed: str | None = None) -> None:
    allowed = {ORIGINAL} | ({confirmed} if confirmed else set())
    assert h.binance.online_prices() <= allowed, h.binance.timeline


async def run_reprice(h: Harness, price: str = NEW) -> Any:
    action = await h.propose(price)
    return await h.confirm(action, price)


# --- the normal paths --------------------------------------------------------------------


async def test_online_ad_goes_offline_is_repriced_verified_and_published() -> None:
    h = harness()
    result = await run_reprice(h)
    assert result.state is ActionState.PUBLISHED
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online"]
    assert h.binance.price == NEW
    assert h.binance.status == CODES.online
    # Before publishing, the new price only ever existed on an offline ad.
    assert next((e, s, p) for e, s, p in h.binance.timeline if p == NEW) == (
        "reprice",
        CODES.offline,
        NEW,
    )
    assert_never_wrong_online(h, NEW)


async def test_offline_ad_is_repriced_and_stays_offline() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    result = await run_reprice(h)
    assert result.state is ActionState.REPRICED_OFFLINE
    assert h.binance.write_labels() == ["reprice"]
    assert h.binance.status == CODES.offline
    assert h.binance.online_prices() == set()


async def test_the_update_body_resends_the_full_ad_with_only_the_price_changed() -> None:
    h = harness()
    await run_reprice(h)
    _, body = h.binance.writes[1]
    original = ad_raw()
    assert body["price"] == NEW
    assert body["advNo"] == ADV_NO
    for name, value in body.items():
        if name not in {"price", "advNo"}:
            assert value == original[name], name
    assert "advStatus" not in body
    assert "surplusAmount" not in body


async def test_dry_run_sends_no_write() -> None:
    h = harness(cfg=config(dry_run=True))
    result = await run_reprice(h)
    assert result.state is ActionState.DRY_RUN_DONE
    assert h.binance.writes == []
    assert any(e.event == "WOULD_SEND" for e in h.store.events(result.id))


async def test_a_client_that_cannot_write_is_always_a_dry_run() -> None:
    h = harness(binance=FakeBinance(sends_writes=False))
    result = await run_reprice(h)
    assert result.state is ActionState.DRY_RUN_DONE
    assert result.dry_run is True
    assert h.binance.writes == []


# --- guardrails at proposal ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "ref", "failure"),
    [
        ("3800.00", reference(), "OUTSIDE_BAND"),  # +270 bps
        ("3690.00", reference(), "UNDERCUT"),  # -27 bps on a sell ad
        ("3740.00", reference("3700.00"), "STEP_TOO_LARGE"),  # +108 bps from 3700
        ("3710.005", reference(), "TOO_PRECISE"),
        (ORIGINAL, reference(), "UNCHANGED"),
        (NEW, reference(age_seconds=120), "REFERENCE_STALE"),
        (NEW, reference(data_mode="MOCK"), "REFERENCE_NOT_LIVE"),
    ],
)
async def test_guardrails_refuse_a_proposal(price: str, ref: Any, failure: str) -> None:
    h = harness(ref=ref)
    with pytest.raises(MerchantActionError, match=failure):
        await h.propose(price)
    assert h.store.rows == {}
    assert h.binance.writes == []


async def test_no_reference_means_no_proposal() -> None:
    h = harness()
    h.store.references.clear()
    with pytest.raises(MerchantActionError, match="REFERENCE_MISSING"):
        await h.propose()


@pytest.mark.parametrize("price", ["3,710", "3.71e3", "-3710", " 3710", "0", "NaN", "3710."])
async def test_only_plain_decimal_prices_are_accepted(price: str) -> None:
    h = harness()
    with pytest.raises(MerchantActionError):
        await h.propose(price)


async def test_a_floating_price_ad_cannot_be_repriced() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(priceType=2)))
    with pytest.raises(MerchantActionError, match="NOT_FIXED_PRICE"):
        await h.propose()


async def test_unverified_status_codes_block_every_action() -> None:
    h = harness(cfg=config(status_codes=None))
    with pytest.raises(MerchantActionError, match="not verified"):
        await h.propose()
    with pytest.raises(MerchantActionError, match="not verified"):
        await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)


async def test_an_unmapped_status_code_is_refused() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=2)))
    with pytest.raises(MerchantActionError, match="status"):
        await h.propose()


@pytest.mark.parametrize(
    "flags",
    [
        {"enableReading": True, "enableWithdrawals": True, "enableC2cAdWrite": True},
        {"enableReading": True, "enableInternalTransfer": True},
        {"enableReading": True, "enableSpotAndMarginTrading": True},
        {"enableReading": True, "enableSomethingNew": True},
        {"enableC2cAdWrite": True},
    ],
)
async def test_an_unsafe_key_is_refused(flags: dict[str, bool]) -> None:
    h = harness(binance=FakeBinance(flags=flags))
    with pytest.raises(MerchantActionError, match="unsafe merchant key"):
        await h.propose()


async def test_a_key_without_ip_restriction_is_refused() -> None:
    h = harness(binance=FakeBinance(ip_restricted=False))
    with pytest.raises(MerchantActionError, match="IP"):
        await h.propose()


# --- confirmation and MFA ---------------------------------------------------------------------


async def test_the_retyped_price_must_match_exactly() -> None:
    h = harness()
    action = await h.propose()
    for typed in ("3701.00", "3710.0O", None):
        with pytest.raises(MerchantActionError):
            await h.workflow.confirm_and_execute(
                action.public_id, by=OPERATOR, creds=h.creds(typed)
            )
    assert h.store.get_action(action.public_id).state is ActionState.PROPOSED  # type: ignore[union-attr]
    # Equal value, other spelling: accepted (exact numeric equality).
    result = await h.workflow.confirm_and_execute(
        action.public_id, by=OPERATOR, creds=h.creds("3710.0")
    )
    assert result.state is ActionState.PUBLISHED


async def test_a_wrong_passphrase_or_code_is_refused_and_counted() -> None:
    h = harness()
    action = await h.propose()
    for creds in (
        Credentials("wrong passphrase!!", h.code(), NEW),
        Credentials("correct horse battery staple", "000000", NEW),
    ):
        with pytest.raises(MerchantActionError, match="not correct"):
            await h.workflow.confirm_and_execute(action.public_id, by=OPERATOR, creds=creds)
    assert h.store.active_operator().failures.failed_attempts == 2  # type: ignore[union-attr]
    assert h.binance.writes == []


async def test_five_failures_lock_confirmation() -> None:
    h = harness()
    action = await h.propose()
    for _ in range(5):
        with pytest.raises(MerchantActionError):
            await h.workflow.confirm_and_execute(
                action.public_id, by=OPERATOR, creds=Credentials("nope nope nope", "1", NEW)
            )
    with pytest.raises(MerchantActionError, match="too many"):
        await h.confirm(action)
    h.clock.advance(16 * 60)
    with pytest.raises(MerchantActionError, match="expired"):
        await h.confirm(action)


async def test_only_the_enrolled_operator_can_confirm() -> None:
    h = harness()
    action = await h.propose()
    with pytest.raises(MerchantActionError, match="enrolled operator"):
        await h.workflow.confirm_and_execute(action.public_id, by="Someone", creds=h.creds(NEW))
    h2 = harness(enroll=False)
    action2 = await h2.propose()
    with pytest.raises(MerchantActionError, match="no operator"):
        await h2.confirm(action2)


async def test_a_confirmation_cannot_be_replayed() -> None:
    h = harness()
    action = await h.propose()
    creds = h.creds(NEW)
    first = await h.workflow.confirm_and_execute(action.public_id, by=OPERATOR, creds=creds)
    assert first.state is ActionState.PUBLISHED
    writes = list(h.binance.writes)
    with pytest.raises(MerchantActionError, match="PUBLISHED"):
        await h.workflow.confirm_and_execute(action.public_id, by=OPERATOR, creds=creds)
    assert h.binance.writes == writes


async def test_a_code_works_once_even_for_another_action() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    first = await h.propose()
    creds = h.creds(NEW)
    await h.workflow.confirm_and_execute(first.public_id, by=OPERATOR, creds=creds)
    h.clock.advance(61)
    h.store.set_reference(reference("3710.00", age_seconds=-55))
    second = await h.propose("3715.00")
    with pytest.raises(MerchantActionError, match="not correct"):
        await h.workflow.confirm_and_execute(
            second.public_id, by=OPERATOR, creds=replace(creds, retyped_price="3715.00")
        )


async def test_an_expired_proposal_cannot_be_confirmed() -> None:
    h = harness()
    action = await h.propose()
    h.clock.advance(121)
    with pytest.raises(MerchantActionError, match="expired"):
        await h.confirm(action)
    assert h.store.get_action(action.public_id).state is ActionState.EXPIRED  # type: ignore[union-attr]
    assert h.binance.writes == []


# --- checks immediately before sending -----------------------------------------------------------


async def test_a_concurrent_edit_before_execution_aborts_without_writing() -> None:
    h = harness()
    action = await h.propose()
    h.binance.raw["remarks"] = "edited in the Binance app"
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "AD_CHANGED")
    assert h.binance.writes == []


async def test_a_price_change_in_the_app_before_execution_aborts() -> None:
    h = harness()
    action = await h.propose()
    h.binance.raw["price"] = "3705.00"
    result = await h.confirm(action)
    assert result.state is ActionState.ABORTED
    assert h.binance.writes == []


async def test_a_stale_market_at_execution_aborts() -> None:
    h = harness()
    action = await h.propose()
    h.store.set_reference(reference(age_seconds=90))
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "GUARDRAIL")
    assert h.binance.writes == []


async def test_the_kill_switch_blocks_proposals_and_execution() -> None:
    h = harness()
    h.store.kill = True
    with pytest.raises(MerchantActionError, match="kill switch"):
        await h.propose()
    h.store.kill = False
    action = await h.propose()
    h.store.kill = True
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "KILL_SWITCH")
    assert h.binance.writes == []


async def test_the_daily_cap_and_the_per_ad_interval() -> None:
    h = harness(cfg=config(daily_cap=1), binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    await run_reprice(h)
    h.clock.advance(61)
    h.store.set_reference(reference("3710.00", age_seconds=-55))
    second = await h.propose("3715.00")
    result = await h.confirm(second, "3715.00")
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "DAILY_CAP")

    h2 = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    await run_reprice(h2)
    h2.clock.advance(31)
    h2.store.set_reference(reference("3710.00", age_seconds=-25))
    again = await h2.propose("3715.00")
    result = await h2.confirm(again, "3715.00")
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "MIN_INTERVAL")


async def test_an_open_reprice_blocks_another_on_the_same_ad() -> None:
    h = harness()
    await h.propose()
    with pytest.raises(MerchantActionError, match="PROPOSED"):
        await h.propose("3712.00")


# --- failures after the ad went offline: it stays offline --------------------------------------


async def test_binance_storing_a_different_price_is_never_published() -> None:
    h = harness(binance=FakeBinance(stored_price_override="3710.01"))
    result = await run_reprice(h)
    assert (result.state, result.outcome_code) == (ActionState.HELD_OFFLINE, "PRICE_MISMATCH")
    assert "set_online" not in h.binance.write_labels()
    assert h.binance.status == CODES.offline
    assert_never_wrong_online(h)


async def test_the_market_moving_before_publishing_keeps_the_ad_offline() -> None:
    h = harness()
    action = await h.propose()

    def market_jumps(label: str, raw: dict[str, Any]) -> None:
        if label == "reprice":
            h.store.set_reference(reference("3600.00"))  # now +305 bps away

    h.binance.after_write = market_jumps
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.HELD_OFFLINE, "GUARDRAIL")
    assert h.binance.status == CODES.offline
    assert_never_wrong_online(h)


async def test_a_concurrent_edit_after_going_offline_holds_the_ad_offline() -> None:
    h = harness()
    action = await h.propose()

    def edit(label: str, raw: dict[str, Any]) -> None:
        if label == "set_offline":
            raw["minSingleTransAmount"] = Decimal("60000")

    h.binance.after_write = edit
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.HELD_OFFLINE, "AD_CHANGED")
    assert h.binance.write_labels() == ["set_offline"]


async def test_kill_switch_set_mid_run_holds_the_ad_offline() -> None:
    h = harness()
    action = await h.propose()

    def kill(label: str, raw: dict[str, Any]) -> None:
        if label == "reprice":
            h.store.kill = True

    h.binance.after_write = kill
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.HELD_OFFLINE, "KILL_SWITCH")
    assert "set_online" not in h.binance.write_labels()


async def test_a_rejected_reprice_holds_the_ad_offline() -> None:
    h = harness(binance=FakeBinance(results={"reprice": [WriteResult.REJECTED]}))
    result = await run_reprice(h)
    assert result.state is ActionState.HELD_OFFLINE
    assert h.binance.write_labels() == ["set_offline", "reprice"]
    assert h.binance.status == CODES.offline


async def test_a_failed_verification_read_holds_the_ad_offline() -> None:
    h = harness()
    action = await h.propose()
    reads_so_far = h.binance.reads
    # pre-check read, offline-confirm read, pre-reprice read, then the verify read fails
    h.binance.failing_reads = {reads_so_far + 4}
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.HELD_OFFLINE, "VERIFY_READ_FAILED")
    assert "set_online" not in h.binance.write_labels()


# --- uncertain writes: never retried ------------------------------------------------------------


async def test_an_uncertain_offline_write_stops_everything() -> None:
    h = harness(binance=FakeBinance(results={"set_offline": [WriteResult.UNKNOWN]}))
    result = await run_reprice(h)
    assert (result.state, result.outcome_code) == (ActionState.UNKNOWN, "OFFLINE_UNKNOWN")
    assert h.binance.write_labels() == ["set_offline"]


async def test_an_uncertain_reprice_is_never_retried_or_published() -> None:
    for applied in (False, True):
        h = harness(
            binance=FakeBinance(results={"reprice": [WriteResult.UNKNOWN]}, unknown_applied=applied)
        )
        result = await run_reprice(h)
        assert (result.state, result.outcome_code) == (ActionState.UNKNOWN, "REPRICE_UNKNOWN")
        assert h.binance.write_labels() == ["set_offline", "reprice"]
        assert h.binance.status == CODES.offline
        assert_never_wrong_online(h)


async def test_offline_that_binance_ignores_never_leads_to_a_reprice() -> None:
    h = harness(binance=FakeBinance(ignore_offline=True))
    result = await run_reprice(h)
    assert (result.state, result.outcome_code) == (ActionState.UNKNOWN, "OFFLINE_NOT_CONFIRMED")
    assert h.binance.write_labels() == ["set_offline"]
    assert h.binance.price == ORIGINAL


async def test_an_unknown_action_blocks_new_reprices_until_resolved() -> None:
    h = harness(binance=FakeBinance(results={"reprice": [WriteResult.UNKNOWN]}))
    stuck = await run_reprice(h)
    h.next_step()
    with pytest.raises(MerchantActionError, match="UNKNOWN"):
        await h.propose("3711.00")
    writes = list(h.binance.writes)
    resolved = h.workflow.resolve(stuck.public_id, by=OPERATOR, note="App shows offline, 3700")
    assert resolved.state is ActionState.RESOLVED
    assert h.binance.writes == writes  # resolving never publishes
    with pytest.raises(MerchantActionError):
        h.workflow.resolve(stuck.public_id, by=OPERATOR, note="again")


# --- after publishing: containment ---------------------------------------------------------------


async def test_an_uncertain_publish_triggers_the_failsafe() -> None:
    h = harness(
        binance=FakeBinance(results={"set_online": [WriteResult.UNKNOWN]}, unknown_applied=True)
    )
    result = await run_reprice(h)
    assert (result.state, result.outcome_code) == (ActionState.FAILSAFE_OFFLINE, "PUBLISH_UNKNOWN")
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_a_mismatch_seen_after_publishing_takes_the_ad_offline() -> None:
    h = harness()
    action = await h.propose()

    def drift(label: str, raw: dict[str, Any]) -> None:
        if label == "set_online":
            raw["price"] = "3790.00"  # something changed it the moment it went live

    h.binance.after_write = drift
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.FAILSAFE_OFFLINE, "CHECK_MISMATCH")
    assert h.binance.status == CODES.offline
    assert h.binance.write_labels()[-1] == "set_offline"


async def test_a_failed_failsafe_sets_the_kill_switch() -> None:
    h = harness(
        binance=FakeBinance(
            results={
                "set_online": [WriteResult.UNKNOWN],
                "set_offline": [WriteResult.OK, WriteResult.UNKNOWN],
            },
            unknown_applied=True,
        )
    )
    result = await run_reprice(h)
    assert result.state is ActionState.FAILSAFE_FAILED
    assert h.store.kill is True
    assert h.binance.write_labels().count("set_offline") == 2  # one normal, one fail-safe only


async def test_the_failsafe_sends_exactly_one_write() -> None:
    h = harness(
        binance=FakeBinance(
            results={
                "set_online": [WriteResult.UNKNOWN],
                "set_offline": [WriteResult.OK, WriteResult.REJECTED],
            },
        )
    )
    result = await run_reprice(h)
    assert result.state is ActionState.FAILSAFE_FAILED
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online", "set_offline"]


# --- database failures ----------------------------------------------------------------------------


async def test_a_database_failure_before_a_write_sends_nothing_further() -> None:
    h = harness()
    action = await h.propose()
    h.store.fail_transition_to = {ActionState.REPRICING}
    with pytest.raises(MerchantActionError, match="database error"):
        await h.confirm(action)
    assert h.binance.write_labels() == ["set_offline"]
    assert h.binance.price == ORIGINAL


async def test_a_database_failure_after_publishing_contains_the_ad() -> None:
    h = harness()
    action = await h.propose()
    h.store.fail_transition_to = {ActionState.CHECKING}
    with pytest.raises(MerchantActionError, match="Offline was attempted"):
        await h.confirm(action)
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_a_stuck_action_is_recovered_without_any_write() -> None:
    h = harness()
    action = await h.propose()
    h.store.fail_transition_to = {ActionState.VERIFYING}
    with pytest.raises(MerchantActionError):
        await h.confirm(action)
    stuck = h.store.get_action(action.public_id)
    assert stuck is not None
    assert stuck.state is ActionState.REPRICING
    with pytest.raises(MerchantActionError, match="still be running"):
        h.workflow.recover(action.public_id, by=OPERATOR, note="app shows offline")
    h.store.fail_transition_to = set()
    h.clock.advance(300)
    writes = list(h.binance.writes)
    recovered = h.workflow.recover(action.public_id, by=OPERATOR, note="app shows offline")
    assert recovered.state is ActionState.UNKNOWN
    assert h.binance.writes == writes


# --- emergency containment ------------------------------------------------------------------------


async def test_emergency_offline_needs_mfa_and_sets_the_kill_switch() -> None:
    h = harness()
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    assert h.store.kill is True
    assert h.binance.writes == []
    with pytest.raises(MerchantActionError):
        await h.workflow.confirm_and_execute(
            action.public_id, by=OPERATOR, creds=Credentials("bad passphrase!!", "000000")
        )
    result = await h.confirm(action)
    assert (result.kind, result.state) == (ActionKind.GO_OFFLINE, ActionState.OFFLINE_DONE)
    assert h.binance.write_labels() == ["set_offline"]
    assert h.binance.status == CODES.offline


async def test_emergency_offline_works_with_the_kill_switch_on_and_a_reprice_open() -> None:
    h = harness()
    reprice = await h.propose()
    h.store.kill = True
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    assert h.store.get_action(reprice.public_id).state is ActionState.CANCELLED  # type: ignore[union-attr]
    result = await h.confirm(action)
    assert result.state is ActionState.OFFLINE_DONE


async def test_emergency_offline_of_an_offline_ad_sends_nothing() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.OFFLINE_DONE, "ALREADY_OFFLINE")
    assert h.binance.writes == []


async def test_emergency_offline_failures_are_reported_not_retried() -> None:
    for scripted, state in (
        (WriteResult.REJECTED, ActionState.REJECTED),
        (WriteResult.NOT_SENT, ActionState.REJECTED),
        (WriteResult.UNKNOWN, ActionState.UNKNOWN),
    ):
        h = harness(binance=FakeBinance(results={"set_offline": [scripted]}))
        action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
        result = await h.confirm(action)
        assert result.state is state
        assert h.binance.write_labels() == ["set_offline"]


async def test_emergency_offline_never_changes_a_price() -> None:
    h = harness()
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    assert action.new_price is None
    assert action.request_body is None
    await h.confirm(action)
    assert "reprice" not in h.binance.write_labels()
    assert "set_online" not in h.binance.write_labels()


async def test_the_kill_switch_is_cleared_only_with_mfa() -> None:
    h = harness()
    h.store.kill = True
    with pytest.raises(MerchantActionError):
        h.workflow.clear_kill_switch(
            by=OPERATOR, reason="trial", creds=Credentials("bad passphrase!!", "123456")
        )
    assert h.store.kill is True
    h.workflow.clear_kill_switch(by=OPERATOR, reason="trial", creds=h.creds())
    assert h.store.kill is False


async def test_cancel_only_from_proposed() -> None:
    h = harness()
    action = await h.propose()
    assert h.workflow.cancel(action.public_id, by=OPERATOR).state is ActionState.CANCELLED
    with pytest.raises(Exception, match="expected PROPOSED"):
        h.workflow.cancel(action.public_id, by=OPERATOR)


async def test_every_step_is_in_the_audit_log() -> None:
    h = harness()
    result = await run_reprice(h)
    events = [e.event for e in h.store.events(result.id)]
    for expected in (
        "PROPOSED",
        "CONFIRMED",
        "TAKING_OFFLINE",
        "REPRICING",
        "VERIFYING",
        "PUBLISHING",
        "CHECKING",
        "PUBLISHED",
        "GUARDRAILS",
    ):
        assert expected in events
    assert events.count("WRITE") == 3
    text = repr([e.detail for e in h.store.events(result.id)])
    assert "horse" not in text  # no passphrase


# --- property: no scripted failure ever publishes a wrong price -----------------------------------


@pytest.mark.parametrize("label", ["set_offline", "reprice", "set_online"])
@pytest.mark.parametrize(
    "result", [WriteResult.OK, WriteResult.REJECTED, WriteResult.UNKNOWN, WriteResult.NOT_SENT]
)
@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("override", [None, "3710.01"])
async def test_no_failure_combination_publishes_a_wrong_price(
    label: str, result: WriteResult, applied: bool, override: str | None
) -> None:
    h = harness(
        binance=FakeBinance(
            results={label: [result]}, unknown_applied=applied, stored_price_override=override
        )
    )
    outcome = await run_reprice(h)
    assert_never_wrong_online(h, NEW)
    if outcome.state is ActionState.PUBLISHED:
        assert h.binance.price == NEW
        assert h.binance.status == CODES.online
    else:
        # Anything but a clean publish ends with the ad offline or untouched at its old price.
        assert h.binance.status == CODES.offline or h.binance.price == ORIGINAL
    assert len(h.binance.writes) <= 4
    assert sum(1 for x in h.binance.write_labels() if x == "reprice") <= 1


async def test_timeouts_on_every_read_position_never_publish_a_wrong_price() -> None:
    for position in range(1, 9):
        h = harness()
        action = await h.propose()
        h.binance.failing_reads = {h.binance.reads + position}
        with contextlib.suppress(MerchantActionError):
            await h.confirm(action)
        assert_never_wrong_online(h, NEW)
        state = h.store.get_action(action.public_id).state  # type: ignore[union-attr]
        if state is not ActionState.PUBLISHED:
            assert h.binance.status == CODES.offline or h.binance.price == ORIGINAL


async def test_proposal_validity_window_is_short() -> None:
    h = harness()
    action = await h.propose()
    assert action.expires_at - action.proposed_at == timedelta(seconds=120)


# --- the price as proposed survives storage ------------------------------------------------------


async def test_proposed_price_keeps_the_written_scale_after_storage_widens_it() -> None:
    from app.services.merchant.workflow import proposed_price

    h = harness()
    stored = await h.propose("3710.00")
    assert str(stored.new_price) == "3710.000000000000000000"  # as NUMERIC(38,18) returns it
    price = proposed_price(stored)
    assert price is not None
    assert str(price) == "3710.00"
    assert proposed_price(replace(stored, request_body={"price": "3711.00"})) is None
    assert proposed_price(replace(stored, request_body={"price": 3710.0})) is None
    assert proposed_price(replace(stored, request_body={})) is None
    assert proposed_price(replace(stored, request_body={"price": "-1"})) is None
    assert proposed_price(replace(stored, new_price=None)) is None


async def test_a_body_that_disagrees_with_the_stored_price_aborts_before_any_write() -> None:
    h = harness()
    action = await h.propose()
    row = h.store.rows[action.id]
    assert row.action.request_body is not None
    row.action = replace(row.action, request_body={**row.action.request_body, "price": "3790.00"})
    done = await h.confirm(action)
    assert done.state is ActionState.ABORTED
    assert done.outcome_code == "STORED_PRICE_MISMATCH"
    assert h.binance.write_labels() == []


# --- review follow-ups: uncertain writes, containment, key checks at each write -------------------


async def test_an_uncertain_reprice_is_read_and_contained_if_the_ad_went_online() -> None:
    def operator_publishes_in_the_app(label: str, raw: dict[str, Any]) -> None:
        if label == "reprice":
            raw["advStatus"] = CODES.online

    h = harness(
        binance=FakeBinance(
            results={"reprice": [WriteResult.UNKNOWN]},
            unknown_applied=True,
            after_write=operator_publishes_in_the_app,
        )
    )
    result = await run_reprice(h)
    assert (result.state, result.outcome_code) == (
        ActionState.FAILSAFE_OFFLINE,
        "REPRICE_UNKNOWN_ONLINE_AT_OTHER_PRICE",
    )
    # The uncertain reprice is never resent; the one fail-safe Offline is.
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_an_uncertain_offline_at_the_original_price_is_never_resent() -> None:
    h = harness(binance=FakeBinance(results={"set_offline": [WriteResult.UNKNOWN]}))
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.UNKNOWN, "OFFLINE_UNKNOWN")
    assert h.binance.write_labels() == ["set_offline"]


async def test_an_uncertain_offline_with_the_ad_online_at_another_price_is_contained() -> None:
    def edited_in_the_app(label: str, raw: dict[str, Any]) -> None:
        if label == "set_offline" and raw["price"] == ORIGINAL:
            raw["price"] = "3650.00"
            raw["advStatus"] = CODES.online

    h = harness(
        binance=FakeBinance(
            results={"set_offline": [WriteResult.UNKNOWN]},
            unknown_applied=True,
            after_write=edited_in_the_app,
        )
    )
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    result = await h.confirm(action)
    assert result.state is ActionState.FAILSAFE_OFFLINE
    assert h.binance.write_labels() == ["set_offline", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_the_failsafe_offline_is_never_sent_twice_when_recording_it_fails() -> None:
    h = harness(
        binance=FakeBinance(results={"set_online": [WriteResult.UNKNOWN]}, unknown_applied=True)
    )

    def database_dies_after_the_failsafe(label: str, raw: dict[str, Any]) -> None:
        if label == "set_offline" and h.binance.write_labels().count("set_offline") == 2:
            h.store.fail_events = True

    h.binance.after_write = database_dies_after_the_failsafe
    action = await h.propose()
    with pytest.raises(MerchantActionError, match="recover"):
        await h.confirm(action)
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_a_publish_that_cannot_be_stored_is_contained() -> None:
    h = harness()
    h.store.fail_transition_to = {ActionState.PUBLISHED}
    action = await h.propose()
    with pytest.raises(MerchantActionError, match="an Offline was attempted"):
        await h.confirm(action)
    assert h.binance.write_labels() == ["set_offline", "reprice", "set_online", "set_offline"]
    assert h.binance.status == CODES.offline


async def test_the_kill_switch_set_during_the_last_key_check_stops_an_offline_ad_reprice() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    action = await h.propose()
    checks_before = h.binance.key_checks

    def operator_hits_the_kill_switch(count: int) -> None:
        if count == checks_before + 2:  # the check right before the reprice write
            h.store.kill = True

    h.binance.on_key_check = operator_hits_the_kill_switch
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "KILL_SWITCH")
    assert h.binance.writes == []


async def test_an_expired_proposal_stops_an_offline_ad_reprice_before_sending() -> None:
    h = harness(binance=FakeBinance(raw=ad_raw(advStatus=CODES.offline)))
    action = await h.propose()
    checks_before = h.binance.key_checks

    def slow_check(count: int) -> None:
        if count == checks_before + 2:
            h.clock.advance(300)

    h.binance.on_key_check = slow_check
    result = await h.confirm(action)
    assert (result.state, result.outcome_code) == (ActionState.ABORTED, "EXPIRED")
    assert h.binance.writes == []


@pytest.mark.parametrize(
    ("failing_check", "state", "writes"),
    [
        (2, ActionState.ABORTED, []),  # before the first write (pre-send check)
        (3, ActionState.HELD_OFFLINE, ["set_offline"]),  # right before the reprice
        (4, ActionState.HELD_OFFLINE, ["set_offline", "reprice"]),  # right before publishing
    ],
)
async def test_the_key_is_checked_before_each_write(
    failing_check: int, state: ActionState, writes: list[str]
) -> None:
    h = harness()
    action = await h.propose()  # key check 1
    h.binance.failing_key_checks = {failing_check}
    result = await h.confirm(action)
    assert result.state is state
    assert result.outcome_code == "KEY_UNSAFE"
    assert h.binance.write_labels() == writes
    assert h.binance.status == CODES.offline or writes == []
    assert_never_wrong_online(h)


async def test_a_failed_key_check_never_blocks_emergency_offline() -> None:
    h = harness()
    h.binance.failing_key_checks = set(range(1, 10))
    action = await h.workflow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    result = await h.confirm(action)
    assert result.state is ActionState.OFFLINE_DONE
    assert h.binance.status == CODES.offline
    assert "KEY_CHECK_FAILED" in [e.event for e in h.store.events(result.id)]


async def test_a_failed_key_check_never_blocks_the_failsafe() -> None:
    h = harness(
        binance=FakeBinance(results={"set_online": [WriteResult.UNKNOWN]}, unknown_applied=True)
    )
    action = await h.propose()
    h.binance.failing_key_checks = {5}  # the check the fail-safe attempts
    result = await h.confirm(action)
    assert result.state is ActionState.FAILSAFE_OFFLINE
    assert h.binance.status == CODES.offline


async def test_a_non_ascii_code_is_a_counted_failure_not_a_crash() -> None:
    h = harness()
    action = await h.propose()
    fullwidth = "".join(chr(0xFF10 + d) for d in range(1, 7))  # "123456" in fullwidth digits
    creds = Credentials(passphrase=PASSPHRASE, code=fullwidth, retyped_price=NEW)
    with pytest.raises(MerchantActionError):
        await h.workflow.confirm_and_execute(action.public_id, by=OPERATOR, creds=creds)
    assert h.store.active_operator().failures.failed_attempts == 1  # type: ignore[union-attr]
