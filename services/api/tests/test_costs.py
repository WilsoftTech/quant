"""Tariffs, brackets, reviews, version selection and the repository's tariff files."""

from __future__ import annotations

from datetime import date, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.domain.costs import (
    CostBook,
    CostProblem,
    Review,
    ReviewDecision,
    RouteAction,
    SettlementOutcome,
    SettlementRoute,
    Tariff,
    TariffBracket,
    TariffService,
    VerificationStatus,
    Versioned,
    content_hash,
    new_version,
    review_problems,
    select_version,
)
from app.services.costs.evidence import evidence_sha256, visible_text
from app.services.costs.files import CostFileError, load_cost_file, parse_cost_file
from tests.cost_helpers import (
    AIRTEL,
    MTN,
    MTN_WITHDRAW,
    PAY,
    RECEIVE,
    T0,
    TODAY,
    WITHDRAW,
    approved,
    bracket,
    pending,
    rejected,
    review,
    settlement,
    step,
    tariff,
)

D = Decimal
S = TariffService
PROFILES = Path(__file__).resolve().parents[1] / "cost_profiles"


# --- brackets -----------------------------------------------------------------------------------


def test_fixed_and_percentage_charges_and_clamps() -> None:
    assert bracket(fixed="500").charge(D("740000")) == D("500")
    assert bracket(ratio="0.005").charge(D("740000")) == D("3700")
    both = bracket(fixed="100", ratio="0.01", minimum="300", maximum="5000")
    assert both.charge(D("1000")) == D("300")  # 110 raised to the minimum
    assert both.charge(D("50000")) == D("600")
    assert both.charge(D("900000")) == D("5000")  # 9,100 capped at the maximum


def test_bracket_boundaries_are_inclusive_and_gaps_have_no_charge() -> None:
    t = tariff(
        "bands",
        S.WALLET_SEND,
        bracket("500", "2500", fixed="100"),
        bracket("2501", "5000", fixed="200"),
    )
    charges = {
        amount: (b.fixed if (b := t.bracket_for(D(amount))) else None)
        for amount in ("499", "500", "2500", "2500.5", "2501", "5000", "5001")
    }
    assert charges == {
        "499": None,
        "500": D("100"),
        "2500": D("100"),
        "2500.5": None,
        "2501": D("200"),
        "5000": D("200"),
        "5001": None,
    }
    assert t.largest_amount == D("5000")


def test_contradictory_brackets_are_rejected() -> None:
    with pytest.raises(ValidationError, match="contradictory"):
        tariff("x-1", S.WALLET_SEND, bracket("0", "100", fixed="1"), bracket("100", "200"))
    with pytest.raises(ValidationError, match="contradictory"):
        tariff("x-1", S.WALLET_SEND, bracket("0", fixed="1"), bracket("100", "200"))
    with pytest.raises(ValidationError, match="max_amount"):
        bracket("10", "5")
    with pytest.raises(ValidationError, match="maximum"):
        bracket(minimum="5", maximum="1")
    with pytest.raises(ValidationError):
        bracket(ratio="1")
    with pytest.raises(ValidationError):
        TariffBracket(min_amount=D(0), fixed=0.5)  # type: ignore[arg-type]


def test_a_tariff_belongs_to_a_rail_or_to_the_exchange() -> None:
    with pytest.raises(ValidationError, match="payment_method_id"):
        tariff("x-1", S.WALLET_SEND, bracket(fixed="1"), rail=None)
    with pytest.raises(ValidationError, match="payment_method_id"):
        tariff("x-1", S.P2P_TAKER, bracket(fixed="1"), payment_method_id=MTN)


# --- what may be verified -----------------------------------------------------------------------


def test_unknown_is_never_zero_and_zero_needs_evidence() -> None:
    assert tariff("known", S.WALLET_SEND, bracket(fixed="1")).verification_gaps() == []
    unknown = tariff("unknown", S.WALLET_SEND)
    assert unknown.bracket_for(D("1000")) is None
    assert "unknown" in unknown.verification_gaps()[0]
    free = tariff("free", S.WALLET_RECEIVE, bracket())
    assert free.verification_gaps() == []
    unproven = free.model_copy(update={"zero_evidence": None})
    assert "zero_evidence" in unproven.verification_gaps()[0]
    capped = tariff("capped", S.WALLET_SEND, bracket(fixed="1", maximum="0"))
    assert capped.brackets[0].charge(D("1000")) == 0  # a zero clamp is a zero charge too
    assert capped.verification_gaps() == []
    unproven_cap = capped.model_copy(update={"zero_evidence": None})
    assert "zero_evidence" in unproven_cap.verification_gaps()[0]
    unstated = tariff("d-1", S.WALLET_SEND, bracket(fixed="1"), deduction=None)
    assert "deducted" in unstated.verification_gaps()[0]
    withdrawal = tariff("w-1", S.AGENT_WITHDRAWAL, bracket(fixed="1"))
    assert "withdrawal tax" in withdrawal.verification_gaps()[0]


def _problems(content: Tariff, *, latest: int = 1, **changes: object) -> list[str]:
    item = new_version(content, 1, T0)
    decision = review(item.content_sha256).model_copy(update=changes)
    return review_problems(item, decision, latest_version=latest)


def test_reviews_are_bound_to_content_evidence_and_the_latest_version() -> None:
    good = tariff("t-1", S.WALLET_SEND, bracket(fixed="1"))
    assert _problems(good) == []
    assert "different content" in _problems(good, content_sha256="0" * 64)[0]
    assert "not the latest" in _problems(good, latest=2)[0]
    assert "unknown" in _problems(tariff("t-1", S.WALLET_SEND))[0]

    no_hash = good.model_copy(update={"source": good.source.model_copy(update={"sha256": None})})
    assert "evidence" in _problems(no_hash)[0]
    assert _problems(no_hash, evidence_sha256="a" * 64) == []

    dated = good.model_copy(update={"effective_from": date(2026, 6, 1)})
    assert "2026-06-01" in _problems(dated)[0]
    # Rejecting is always possible: also for an old version, and for incomplete content.
    assert _problems(tariff("t-1", S.WALLET_SEND), latest=9, decision=ReviewDecision.REJECTED) == []


def test_a_verification_needs_dates() -> None:
    values = review("a" * 64).model_dump()
    with pytest.raises(ValidationError, match="reverify_by"):
        Review.model_validate({**values, "reverify_by": None})
    with pytest.raises(ValidationError, match="after the review"):
        Review.model_validate({**values, "reverify_by": T0.date() - timedelta(days=1)})


# --- hashes -------------------------------------------------------------------------------------


def test_content_hash_ignores_notation_but_not_values() -> None:
    a = tariff("t-1", S.WALLET_SEND, bracket(fixed="1000"))
    same = tariff("t-1", S.WALLET_SEND, bracket(low="0.0", fixed="1000.00"))
    other = tariff("t-1", S.WALLET_SEND, bracket(fixed="1001"))
    assert content_hash(a) == content_hash(same) != content_hash(other)
    kampala = T0.astimezone(timezone(timedelta(hours=3)))
    moved = a.model_copy(update={"source": a.source.model_copy(update={"retrieved_at": kampala})})
    assert content_hash(moved) == content_hash(a)


def test_json_uses_plain_decimals() -> None:
    """PostgreSQL returns zero as Decimal("0E-18"); clients must not have to parse that."""

    stored = TariffBracket(min_amount=D("0E-18"), fixed=D("0.060000000000000000"), ratio=D("1E-10"))
    data = stored.model_dump(mode="json")
    assert data["min_amount"] == "0.000000000000000000"
    assert data["ratio"] == "0.0000000001"
    assert "E" not in stored.model_dump_json()
    assert TariffBracket.model_validate(data) == stored


def test_altered_content_or_a_foreign_review_does_not_load() -> None:
    a = tariff("t-1", S.WALLET_SEND, bracket(fixed="1000"))
    item = approved(a)
    cheaper = tariff("t-1", S.WALLET_SEND, bracket(fixed="1"))
    data = {name: getattr(item, name) for name in type(item).model_fields}
    with pytest.raises(ValidationError, match="hash"):
        Versioned[Tariff].model_validate({**data, "content": cheaper})
    with pytest.raises(ValidationError, match="different content"):
        Versioned[Tariff].model_validate({**data, "reviews": (review("0" * 64),)})


# --- which version applies ----------------------------------------------------------------------


V1 = tariff("t-1", S.WALLET_SEND, bracket(fixed="100"))
V2 = tariff("t-1", S.WALLET_SEND, bracket(fixed="200"))
V3 = tariff("t-1", S.WALLET_SEND, bracket(fixed="300"))


def test_version_selection_reports_why_nothing_applies() -> None:
    today = TODAY
    assert select_version([], today) is CostProblem.MISSING
    assert select_version([pending(V1)], today) is CostProblem.PENDING_VERIFICATION
    assert select_version([rejected(V1)], today) is CostProblem.REJECTED
    assert select_version([rejected(V1), pending(V2, 2)], today) is CostProblem.PENDING_VERIFICATION
    future = approved(V1, effective_from=today + timedelta(days=1))
    assert select_version([future], today) is CostProblem.NOT_YET_EFFECTIVE
    old_check = approved(V1, reverify_by=today - timedelta(days=1), reviewed_at=T0 - timedelta(9))
    assert select_version([old_check], today) is CostProblem.REVERIFY
    ended = approved(V1.model_copy(update={"effective_to": today - timedelta(days=1)}))
    assert select_version([ended], today) is CostProblem.EXPIRED
    assert ended.status(today) is VerificationStatus.EXPIRED
    assert ended.status(today - timedelta(days=1)) is VerificationStatus.VERIFIED  # last day


def test_a_changed_tariff_is_never_approved_silently() -> None:
    old = approved(V1)
    assert select_version([old], TODAY) == old
    assert select_version([old, pending(V2, 2)], TODAY) is CostProblem.CHANGE_PENDING
    # Rejecting an even newer version does not hide the unreviewed one before it.
    mixed = [old, pending(V2, 2), rejected(V3, 3)]
    assert select_version(mixed, TODAY) is CostProblem.CHANGE_PENDING
    # Once the change itself is rejected, the reviewed version applies again.
    assert select_version([old, rejected(V2, 2)], TODAY) == old
    # A verified newer version settles the question of the older pending ones.
    newest = approved(V3, 3, effective_from=date(2026, 6, 1))
    assert select_version([old, pending(V2, 2), newest], TODAY) == newest


def test_versions_change_on_their_effective_date_and_history_is_reproducible() -> None:
    old = approved(V1, effective_from=date(2026, 1, 1))
    new = approved(V2, 2, effective_from=date(2026, 12, 25))
    assert select_version([new, old], date(2026, 12, 24)) == old
    assert select_version([new, old], date(2026, 12, 25)) == new


def test_two_verified_versions_for_one_date_are_contradictory() -> None:
    assert select_version([approved(V1), approved(V2, 2)], TODAY) is CostProblem.CONTRADICTORY


def test_a_later_rejection_revokes_a_verification() -> None:
    item = approved(V1)
    revoked = item.model_copy(
        update={
            "reviews": (
                *item.reviews,
                review(item.content_sha256, decision=ReviewDecision.REJECTED, reviewed_at=T0),
            )
        }
    )
    assert revoked.status(TODAY) is VerificationStatus.REJECTED
    assert select_version([revoked], TODAY) is CostProblem.REJECTED


def test_only_one_settlement_profile_may_exist() -> None:
    with pytest.raises(ValidationError, match="only one"):
        CostBook(
            profiles=(pending(settlement()), pending(settlement(key="someone-else"))), loaded_at=T0
        )


# --- settlement routes --------------------------------------------------------------------------


def _route(outcome: SettlementOutcome, *steps: object, sell: str = MTN) -> SettlementRoute:
    return SettlementRoute.model_validate(
        {"buy_rail": MTN, "sell_rail": sell, "outcome": outcome, "steps": steps}
    )


def test_a_route_must_describe_what_really_happens() -> None:
    o = SettlementOutcome
    assert _route(o.CASH_WITHDRAWN, PAY, RECEIVE, WITHDRAW).steps[2] == WITHDRAW
    with pytest.raises(ValidationError, match="end in CASH_WITHDRAWN"):
        _route(o.WALLET_RETAINED, PAY, RECEIVE, WITHDRAW)
    with pytest.raises(ValidationError, match="end in WALLET_RETAINED"):
        _route(o.CASH_WITHDRAWN, PAY, RECEIVE)
    with pytest.raises(ValidationError, match="starts by paying"):
        _route(o.WALLET_RETAINED, RECEIVE, PAY)
    with pytest.raises(ValidationError, match="paid once"):
        _route(o.WALLET_RETAINED, PAY, RECEIVE, PAY)
    with pytest.raises(ValidationError, match="nothing can follow"):
        _route(o.CASH_WITHDRAWN, PAY, RECEIVE, WITHDRAW, WITHDRAW)
    away = step(RouteAction.MOVE_FUNDS, AIRTEL, "airtel-send", "mtn-receive", to=MTN)
    with pytest.raises(ValidationError, match="the money is on"):
        _route(o.RETURNED_TO_BUY_RAIL, PAY, RECEIVE, away)


def test_a_charge_cannot_be_listed_twice_in_a_step() -> None:
    with pytest.raises(ValidationError, match="double counting"):
        step(RouteAction.CASH_WITHDRAWAL, MTN, MTN_WITHDRAW, MTN_WITHDRAW)
    route = _route(SettlementOutcome.WALLET_RETAINED, PAY, RECEIVE)
    with pytest.raises(ValidationError, match="only one route"):
        settlement(route, route)


# --- files --------------------------------------------------------------------------------------


def _repository_tariffs() -> dict[str, Tariff]:
    files = sorted((PROFILES / "tariffs").glob("*.toml"))
    assert len(files) == 4
    return {t.key: t for path in files for t in load_cost_file(path).tariffs}


def test_repository_tariffs_carry_provenance_and_never_claim_an_unknown_charge() -> None:
    found = _repository_tariffs()
    assert len(found) == 17
    for item in found.values():
        assert item.source.excerpt
        assert item.source.retrieved_at.tzinfo is not None
        assert item.open_questions, item.key  # the reviewer is told what is not settled
        if any(b.is_free for b in item.brackets):
            assert item.zero_evidence
    # The sources publish no amount for these. They must stay unknown until someone finds one.
    unknown = {key for key, item in found.items() if not item.brackets}
    assert unknown == {
        "airtel-ug-agent-withdrawal",
        "airtel-ug-wallet-send",
        "airtel-ug-wallet-to-bank",
        "airtel-ug-withdrawal-tax",
        "bank-ug-receive",
        "bank-ug-send",
        "bank-ug-to-wallet",
        "binance-p2p-buy-taker",
        "binance-p2p-sell-taker",
        "mtn-ug-wallet-receive",
    }


@pytest.mark.parametrize(
    ("key", "amount", "charge"),
    [
        ("mtn-ug-wallet-send", "500", "100"),
        ("mtn-ug-wallet-send", "5000", "100"),
        ("mtn-ug-wallet-send", "5001", "500"),
        ("mtn-ug-wallet-send", "740000", "1500"),
        ("mtn-ug-wallet-send", "5000000", "2000"),
        ("mtn-ug-wallet-to-bank", "740000", "6150"),
        ("mtn-ug-agent-withdrawal", "1000000", "12500"),
        ("mtn-ug-agent-withdrawal", "1000001", "15000"),
        ("mtn-ug-withdrawal-tax", "1000000", "5000"),
        ("mtn-ug-withdrawal-tax", "4000000", "20000"),
    ],
)
def test_mtn_transcription(key: str, amount: str, charge: str) -> None:
    found = _repository_tariffs()[key].bracket_for(D(amount))
    assert found is not None
    assert found.charge(D(amount)) == D(charge)


def test_mtn_amounts_without_a_published_charge() -> None:
    found = _repository_tariffs()
    assert found["mtn-ug-wallet-send"].bracket_for(D("499")) is None
    assert found["mtn-ug-wallet-send"].bracket_for(D("5000001")) is None
    assert found["mtn-ug-wallet-to-bank"].bracket_for(D("2500")) is None  # N/A in the table
    # The page contradicts itself above 4,000,000, so no tax is assumed there.
    assert found["mtn-ug-withdrawal-tax"].bracket_for(D("4000001")) is None


def test_example_profile_is_valid_and_labelled_fictitious() -> None:
    path = PROFILES / "example.toml"
    profile = load_cost_file(path).settlement_profile
    assert profile is not None
    assert "fictitious" in profile.description.lower()
    known = set(_repository_tariffs())
    assert {k for r in profile.routes for s in r.steps for k in s.tariffs} <= known


def test_invalid_files_are_refused(tmp_path: Path) -> None:
    with pytest.raises(CostFileError, match="TOML"):
        parse_cost_file(b"[[tariffs]")
    with pytest.raises(CostFileError, match="neither"):
        parse_cost_file(b"")
    with pytest.raises(CostFileError, match="cannot read"):
        load_cost_file(tmp_path / "missing.toml")
    text = (PROFILES / "tariffs" / "airtel_ug.toml").read_bytes()
    with pytest.raises(CostFileError, match="more than once"):
        parse_cost_file(text + text)
    with pytest.raises(CostFileError, match=r"surprise|Extra"):
        parse_cost_file(b"surprise = 1\n" + text)
    exact = parse_cost_file(text.replace(b'min_amount = "0"', b"min_amount = 0.1"))
    receive = next(t for t in exact.tariffs if t.brackets)
    assert receive.brackets[0].min_amount == D("0.1")  # parsed as Decimal, never as float


# --- evidence -----------------------------------------------------------------------------------


def test_html_evidence_hash_ignores_scripts_and_other_files_hash_their_bytes(
    tmp_path: Path,
) -> None:
    page = "<html><script nonce='{0}'>x({0})</script><p>Send&nbsp;fee  500</p></html>"
    first, second, changed = (tmp_path / name for name in ("a.html", "b.html", "c.html"))
    first.write_text(page.format(1), encoding="utf-8")
    second.write_text(page.format(2), encoding="utf-8")
    changed.write_text(page.format(1).replace("500", "600"), encoding="utf-8")
    assert visible_text(first.read_text(encoding="utf-8")) == "Send fee 500"
    assert evidence_sha256(first) == evidence_sha256(second) != evidence_sha256(changed)
    pdf, other = tmp_path / "a.pdf", tmp_path / "b.pdf"
    pdf.write_bytes(b"%PDF 1")
    other.write_bytes(b"%PDF 2")
    assert evidence_sha256(pdf) != evidence_sha256(other)
