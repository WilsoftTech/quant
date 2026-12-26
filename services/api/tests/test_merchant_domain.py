"""Phase 09 domain: exact prices, guardrails, ad comparison, state machine, key check, TOTP."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain import totp
from app.domain.market import TradeDirection
from app.domain.merchant_actions import (
    FORBIDDEN_KEY_FLAGS,
    IN_FLIGHT,
    NEEDS_RESOLUTION,
    OPEN_STATES,
    TRANSITIONS,
    ActionState,
    AdStatus,
    AdvertiserSide,
    Guardrail,
    PriceFormatError,
    StatusCodes,
    TransitionError,
    body_changes,
    build_reprice_body,
    check_price,
    decimal_places,
    ensure_transition,
    merchant_key_problems,
    parse_price,
)
from app.providers.binance_merchant.provider import parse_ad
from app.services.merchant import mfa
from tests.merchant_helpers import T0, ad_raw, config, reference

LIMITS = config().limits


def ad(**changes: object):  # type: ignore[no-untyped-def]
    return parse_ad(ad_raw(**changes))


# --- prices ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["", "1e3", "-1", "+1", " 1", "1 ", "1,000", "0", "0.00", "NaN", "Infinity", "1.", ".5"]
)
def test_parse_price_refuses_anything_but_a_plain_positive_decimal(text: str) -> None:
    with pytest.raises(PriceFormatError):
        parse_price(text)


def test_parse_price_refuses_floats() -> None:
    with pytest.raises(PriceFormatError):
        parse_price(3710.5)  # type: ignore[arg-type]


def test_parse_price_is_exact_and_keeps_its_places() -> None:
    assert parse_price("3710.50") == Decimal("3710.50")
    assert decimal_places(parse_price("3710.50")) == 2
    assert decimal_places(Decimal("3700")) == 0


# --- guardrails ---------------------------------------------------------------------------------


def check(price: str, *, side: str = "SELL", current: str = "3700.00", **ref: object):  # type: ignore[no-untyped-def]
    direction = (
        TradeDirection.USER_BUYS_ASSET if side == "SELL" else TradeDirection.USER_SELLS_ASSET
    )
    return check_price(
        ad=ad(tradeType=side, price=current),
        current_price=Decimal(current),
        new_price=Decimal(price),
        payment_method_id="MTNMobileMoney",
        reference=reference(direction=direction, **ref),  # type: ignore[arg-type]
        limits=LIMITS,
        now=T0,
    )


def test_a_reasonable_price_passes() -> None:
    assert check("3710.00").passed


@pytest.mark.parametrize(
    ("side", "price", "failure"),
    [
        ("SELL", "3690.00", Guardrail.UNDERCUT),  # selling cheaper than the market
        ("BUY", "3710.00", Guardrail.UNDERCUT),  # buying dearer than the market
        ("SELL", "3757.00", Guardrail.OUTSIDE_BAND),
        ("BUY", "3643.00", Guardrail.OUTSIDE_BAND),
    ],
)
def test_undercut_and_band_are_side_aware(side: str, price: str, failure: Guardrail) -> None:
    result = check(price, side=side, current=price if failure is Guardrail.UNDERCUT else "3700.00")
    assert failure in result.failures


def test_the_losing_side_limit_is_inclusive_at_its_bound() -> None:
    # 25 bps below 3700 on a sell ad = 3690.75: allowed; one cent lower is not.
    assert Guardrail.UNDERCUT not in check("3690.75", current="3690.75").failures
    assert Guardrail.UNDERCUT in check("3690.74", current="3690.74").failures


def test_the_step_limit_is_measured_from_the_current_price() -> None:
    assert Guardrail.STEP_TOO_LARGE in check("3740.00", current="3700.00").failures
    assert Guardrail.STEP_TOO_LARGE not in check("3737.00", current="3700.00").failures


def test_reference_must_match_the_ad() -> None:
    result = check_price(
        ad=ad(),
        current_price=Decimal("3700.00"),
        new_price=Decimal("3710.00"),
        payment_method_id="MTNMobileMoney",
        reference=reference(direction=TradeDirection.USER_SELLS_ASSET),
        limits=LIMITS,
        now=T0,
    )
    assert Guardrail.REFERENCE_MISMATCH in result.failures
    other_method = check_price(
        ad=ad(),
        current_price=Decimal("3700.00"),
        new_price=Decimal("3710.00"),
        payment_method_id="airtelmoney",
        reference=reference(payment_method_id="airtelmoney"),
        limits=LIMITS,
        now=T0,
    )
    assert Guardrail.PAYMENT_METHOD_NOT_ON_AD in other_method.failures


def test_reference_from_the_future_is_refused() -> None:
    assert Guardrail.REFERENCE_STALE in check("3710.00", age_seconds=-60).failures


@settings(max_examples=300, deadline=None)
@given(
    reference_price=st.decimals(min_value=Decimal("100"), max_value=Decimal("100000"), places=2),
    offset_bps=st.integers(min_value=-2000, max_value=2000),
    side=st.sampled_from(["SELL", "BUY"]),
)
def test_no_price_outside_the_limits_ever_passes(
    reference_price: Decimal, offset_bps: int, side: str
) -> None:
    new = (reference_price * (1 + Decimal(offset_bps) / 10_000)).quantize(Decimal("0.01"))
    if new <= 0:
        return
    direction = (
        TradeDirection.USER_BUYS_ASSET if side == "SELL" else TradeDirection.USER_SELLS_ASSET
    )
    current = reference_price.quantize(Decimal("0.01"))
    result = check_price(
        ad=ad(tradeType=side, price=str(current)),
        current_price=current,
        new_price=new,
        payment_method_id="MTNMobileMoney",
        reference=reference(str(reference_price), direction=direction),
        limits=LIMITS,
        now=T0,
    )
    if result.passed:
        deviation = (new - reference_price) / reference_price * 10_000
        step = (new - current) / current * 10_000
        undercut = -deviation if side == "SELL" else deviation
        assert abs(deviation) <= LIMITS.max_deviation_bps
        assert abs(step) <= LIMITS.max_step_bps
        assert undercut <= LIMITS.max_undercut_bps


# --- ads and bodies -------------------------------------------------------------------------------


def test_status_codes_map_only_known_numbers() -> None:
    codes = StatusCodes(online=1, offline=3)
    assert codes.read(1) is AdStatus.ONLINE
    assert codes.read(3) is AdStatus.OFFLINE
    assert codes.read(2) is AdStatus.UNKNOWN
    assert codes.read(4) is AdStatus.UNKNOWN
    assert codes.read(None) is AdStatus.UNKNOWN
    with pytest.raises(ValueError, match="differ"):
        StatusCodes(online=1, offline=1)


def test_the_reprice_body_changes_the_price_only() -> None:
    read = ad()
    body = build_reprice_body(read, Decimal("3710.00"))
    assert body_changes(read, body) == {"price"}
    assert body["price"] == "3710.00"
    assert "advStatus" not in body
    assert "surplusAmount" not in body
    numeric = ad(price=Decimal("3700.00"))
    assert build_reprice_body(numeric, Decimal("3710.00"))["price"] == Decimal("3710.00")


def test_body_changes_detects_any_other_change() -> None:
    read = ad()
    body = build_reprice_body(read, Decimal("3710.00"))
    assert body_changes(read, {**body, "remarks": "x"}) == {"price", "remarks"}
    assert "advNo" in body_changes(read, {**body, "advNo": "999"})


def test_advertiser_side_maps_to_the_market_it_competes_in() -> None:
    assert AdvertiserSide.SELL.market_direction is TradeDirection.USER_BUYS_ASSET
    assert AdvertiserSide.BUY.market_direction is TradeDirection.USER_SELLS_ASSET


def test_fingerprint_ignores_volatile_fields_only() -> None:
    base = ad()
    assert ad(surplusAmount=Decimal("1")).fingerprint() == base.fingerprint()
    assert ad(advStatus=3).fingerprint() == base.fingerprint()
    assert ad(remarks="other").fingerprint() != base.fingerprint()
    assert ad(price="3701.00").fingerprint() != base.fingerprint()
    assert ad(price="3701.00").fingerprint(include_price=False) == base.fingerprint(
        include_price=False
    )


# --- state machine --------------------------------------------------------------------------------


def test_terminal_states_never_lead_anywhere_but_resolved() -> None:
    for state in ActionState:
        targets = TRANSITIONS.get(state, frozenset())
        if state in NEEDS_RESOLUTION:
            assert targets == {ActionState.RESOLVED}
        elif state not in IN_FLIGHT and state is not ActionState.PROPOSED:
            assert targets == frozenset(), state


def test_nothing_ever_returns_to_publishing_after_a_failure() -> None:
    reach_publish = {s for s, t in TRANSITIONS.items() if ActionState.PUBLISHING in t}
    assert reach_publish == {ActionState.VERIFYING}
    for failed in (ActionState.HELD_OFFLINE, ActionState.UNKNOWN, ActionState.FAILSAFE):
        assert ActionState.PUBLISHING not in TRANSITIONS.get(failed, frozenset())
    assert TRANSITIONS[ActionState.FAILSAFE] == {
        ActionState.FAILSAFE_OFFLINE,
        ActionState.FAILSAFE_FAILED,
    }


def test_disallowed_transitions_raise() -> None:
    with pytest.raises(TransitionError):
        ensure_transition(ActionState.PROPOSED, ActionState.PUBLISHING)
    with pytest.raises(TransitionError):
        ensure_transition(ActionState.HELD_OFFLINE, ActionState.PUBLISHING)


def test_the_migration_freezes_the_same_transitions() -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parents[1] / "migrations" / "versions" / "0009_merchant_actions.py"
    spec = importlib.util.spec_from_file_location("m0009", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    domain = {(a.value, b.value) for a, bs in TRANSITIONS.items() for b in bs}
    assert set(module._TRANSITIONS) == domain
    assert set(module._STATES) == {s.value for s in ActionState}
    assert set(module._IN_FLIGHT) == {s.value for s in IN_FLIGHT}
    assert set(module._OPEN) == {s.value for s in OPEN_STATES}

    from app.database import models

    assert set(models._MERCHANT_IN_FLIGHT_STATES) == {s.value for s in IN_FLIGHT}
    assert ", ".join(f"'{s}'" for s in module._OPEN) == models._MERCHANT_OPEN


# --- merchant key ---------------------------------------------------------------------------------


def test_the_key_check_fails_closed_without_a_named_write_flag() -> None:
    flags = {"enableReading": True, "enableC2cAdWrite": True}
    assert merchant_key_problems(flags, ip_restricted=True, write_flag=None)
    assert merchant_key_problems(flags, ip_restricted=True, write_flag="enableC2cAdWrite") == ()


@pytest.mark.parametrize("flag", sorted(FORBIDDEN_KEY_FLAGS))
def test_forbidden_flags_are_refused_even_if_named(flag: str) -> None:
    flags = {"enableReading": True, flag: True}
    assert merchant_key_problems(flags, ip_restricted=True, write_flag=flag)


# --- TOTP (RFC 4226 Appendix D, RFC 6238 Appendix B) ----------------------------------------------

RFC_SECRET = b"12345678901234567890"


def test_hotp_matches_rfc_4226() -> None:
    expected = ["755224", "287082", "359152", "969429", "338314",
                "254676", "287922", "162583", "399871", "520489"]  # fmt: skip
    assert [totp.hotp(RFC_SECRET, i) for i in range(10)] == expected


@pytest.mark.parametrize(
    ("seconds", "code"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_rfc_6238_sha1(seconds: int, code: str) -> None:
    at = datetime.fromtimestamp(seconds, UTC)
    assert totp.totp(RFC_SECRET, at, digits=8) == code


def test_verify_accepts_one_step_of_drift_and_refuses_replays() -> None:
    secret = totp.generate_secret()
    now = T0
    code = totp.totp(secret, now)
    step = totp.time_step(now)
    assert totp.verify(secret, code, now, after_step=None) == step
    assert totp.verify(secret, code, now + timedelta(seconds=30), after_step=None) == step
    assert totp.verify(secret, code, now + timedelta(seconds=90), after_step=None) is None
    assert totp.verify(secret, code, now, after_step=step) is None
    assert totp.verify(secret, "12345", now, after_step=None) is None
    assert totp.verify(secret, "abcdef", now, after_step=None) is None


def test_provisioning_uri_shape() -> None:
    uri = totp.provisioning_uri(RFC_SECRET, account="Op")
    assert uri.startswith("otpauth://totp/Wilsoft%20Quant%3AOp?secret=")
    assert "digits=6" in uri
    assert "period=30" in uri


# --- passphrase vault and lockout -----------------------------------------------------------------


def test_the_secret_is_sealed_under_the_passphrase() -> None:
    sealed = mfa.seal(b"s" * 20, "a long passphrase here", n=2**14)
    assert b"s" * 20 not in sealed.ciphertext
    assert mfa.unseal(sealed, "a long passphrase here") == b"s" * 20
    with pytest.raises(mfa.MfaError, match="not correct"):
        mfa.unseal(sealed, "a long passphrase herE")


def test_short_passphrases_are_refused() -> None:
    with pytest.raises(mfa.MfaError, match="12"):
        mfa.seal(b"s" * 20, "short")


def test_lockout_after_five_failures_within_fifteen_minutes() -> None:
    state = mfa.NO_FAILURES
    for _ in range(4):
        state = mfa.after_failure(state, T0)
    assert not mfa.is_locked(state, T0)
    state = mfa.after_failure(state, T0)
    assert mfa.is_locked(state, T0)
    assert not mfa.is_locked(state, T0 + timedelta(minutes=15))
    spread = mfa.NO_FAILURES
    for minute in range(0, 80, 16):
        spread = mfa.after_failure(spread, T0 + timedelta(minutes=minute))
    assert not mfa.is_locked(spread, T0 + timedelta(minutes=80))


def test_the_lockout_window_slides() -> None:
    # Five failures within 13 s lock, even though the first of the six is 903 s back.
    state = mfa.NO_FAILURES
    for second in (0, 890, 892, 894, 901):
        state = mfa.after_failure(state, T0 + timedelta(seconds=second))
        assert not mfa.is_locked(state, T0 + timedelta(seconds=second))
    state = mfa.after_failure(state, T0 + timedelta(seconds=903))
    assert mfa.is_locked(state, T0 + timedelta(seconds=903))
    assert state.failed_attempts == 5  # only the last five are kept


def test_failures_older_than_the_window_drop_out() -> None:
    state = mfa.NO_FAILURES
    for second in (0, 60, 120, 180):
        state = mfa.after_failure(state, T0 + timedelta(seconds=second))
    state = mfa.after_failure(state, T0 + timedelta(seconds=900))  # the first is 900 s old
    assert state.failed_attempts == 4
    assert not mfa.is_locked(state, T0 + timedelta(seconds=900))


def test_totp_refuses_non_ascii_digits() -> None:
    secret = b"12345678901234567890"
    code = totp.totp(secret, T0)
    fullwidth = "".join(chr(0xFF10 + int(c)) for c in code)  # FULLWIDTH DIGIT ZERO onwards
    superscript = "\u00b9\u00b2\u00b3\u2074\u2075\u2076"
    assert totp.verify(secret, fullwidth, T0, after_step=None) is None
    assert totp.verify(secret, superscript, T0, after_step=None) is None
    assert totp.verify(secret, code, T0, after_step=None) is not None
