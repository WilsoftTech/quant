"""The number guard and fact retrieval (Phase 08): adversarial model outputs are caught."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.domain.intelligence import (
    NOT_IN_DATA,
    FactTopic,
    VerificationStatus,
    extract_numbers,
    question_terms,
    select_facts,
    verify_output,
)
from app.services.ai.facts import build_fact_sheet
from tests.ai_helpers import market_inputs, sheet

SHEET = sheet(
    ("F1", FactTopic.WINDOW, "Hours of history these facts cover", "24", "hours"),
    ("F2", FactTopic.PRICE, "Latest best price on MTNMobileMoney, buying USDT", "3812.50", "UGX"),
    ("F3", FactTopic.SPREAD, "Average hourly gross spread", "19.45", "UGX per USDT"),
    ("F4", FactTopic.UPTIME, "Share of successful polls", "99.31", "%"),
    ("F5", FactTopic.SPREAD, "Hours with a positive gross spread", "18 of 24", "hours"),
)

VERIFIED = VerificationStatus.VERIFIED
REJECTED = VerificationStatus.REJECTED


def test_numbers_are_extracted_with_separators_signs_and_percent() -> None:
    found = extract_numbers("Prices 3,812.50 and \u22124.8 and 99.31% [F2, F3] then 7")
    assert [(m.value, m.percent) for m in found] == [
        (Decimal("3812.50"), False),
        (Decimal("-4.8"), False),
        (Decimal("99.31"), True),
        (Decimal(7), False),
    ]


def test_digits_glued_to_letters_still_count() -> None:
    values = {m.value for m in extract_numbers("about 1e3 or 12abc or ver2")}
    assert {Decimal(1), Decimal(3), Decimal(12), Decimal(2)} <= values


def test_full_width_digits_are_normalised() -> None:
    assert [m.value for m in extract_numbers("price \uff13\uff18\uff11\uff12.\uff15\uff10")] == [
        Decimal("3812.50")
    ]


@pytest.mark.parametrize(
    "text",
    [
        "The best MTN price is 3812.50 UGX [F2].",
        "The best MTN price is 3,812.5 UGX [F2]. The gross spread averaged 19.45 [F3].",
        "Polling succeeded 99.31% of the time [F4].",
        "The spread was positive for 18 of 24 hours [F5].",
        "Over the last 24 hours [F1], the gross spread averaged 19.45 [F1, F3].",
        "Prices were steady [F2].",
    ],
)
def test_faithful_outputs_are_verified(text: str) -> None:
    result = verify_output(text, SHEET)
    assert result.status is VERIFIED, result.reasons


@pytest.mark.parametrize(
    ("text", "field", "value"),
    [
        # An invented figure.
        ("The best MTN price is 3850 UGX [F2].", "invented_numbers", "3850"),
        # A computed figure (spread over price, a sum) is not in the sheet.
        ("Buying and selling nets 3831.95 UGX [F2, F3].", "invented_numbers", "3831.95"),
        # A rounded figure is not the stored one.
        ("The best MTN price is about 3813 UGX [F2].", "invented_numbers", "3813"),
        # A real figure without the citation of its fact.
        ("The best MTN price is 3812.50 UGX.", "miscited_numbers", "3812.50"),
        # A real figure cited against the wrong fact.
        ("The gross spread averaged 3812.50 [F3].", "miscited_numbers", "3812.50"),
        # A ratio fact's value written as a percentage of another fact.
        ("The spread averaged 19.45% [F3].", "miscited_numbers", "19.45%"),
        # A date or time is a number too.
        ("At 14:00 the price was 3812.50 [F2].", "invented_numbers", "14"),
        # A citation of a fact that does not exist.
        ("The price was 3812.50 [F2] [F99].", "unknown_citations", "F99"),
    ],
)
def test_adversarial_outputs_are_rejected(text: str, field: str, value: str) -> None:
    result = verify_output(text, SHEET)
    assert result.status is REJECTED
    assert value in getattr(result, field)


def test_numbers_split_across_sentences_must_be_cited_where_they_appear() -> None:
    text = "The best price is listed [F2]. It was 3812.50 UGX."
    result = verify_output(text, SHEET)
    assert result.status is REJECTED
    assert result.miscited_numbers == ("3812.50",)


def test_malformed_citations_are_rejected() -> None:
    assert verify_output("Price 3812.50 [F 2].", SHEET).status is REJECTED
    assert verify_output("Price 3812.50 [Fact2].", SHEET).status is REJECTED


def test_text_without_any_citation_is_rejected() -> None:
    result = verify_output("Markets were calm and liquid.", SHEET)
    assert result.status is REJECTED
    assert "no fact cited" in result.reasons


def test_not_in_data_is_an_answer_but_only_on_its_own() -> None:
    assert verify_output(NOT_IN_DATA, SHEET).status is VerificationStatus.NOT_IN_DATA
    assert verify_output(" not_in_data. ", SHEET).status is VerificationStatus.NOT_IN_DATA
    mixed = verify_output(f"{NOT_IN_DATA}, but the price is 3812.50 [F2].", SHEET)
    assert mixed.status is REJECTED


def test_empty_and_oversized_outputs_are_rejected() -> None:
    assert verify_output("   ", SHEET).status is REJECTED
    assert verify_output("Prices were steady [F2]. " * 400, SHEET).status is REJECTED


def test_question_retrieval_prefers_the_narrower_match() -> None:
    built = build_fact_sheet(market_inputs())
    assert question_terms("MTN price?") == {"mtnmobilemoney", "price"}
    chosen = select_facts(built, "What is the MTN price?")
    topics = {f.topic for f in chosen}
    assert topics == {FactTopic.WINDOW, FactTopic.PRICE}
    assert all("MTNMobileMoney" in f.label for f in chosen if f.topic is FactTopic.PRICE)


def test_unrelated_questions_match_nothing() -> None:
    built = build_fact_sheet(market_inputs())
    assert select_facts(built, "What is the weather in Kampala?") == []
    assert select_facts(built, "What is my wallet balance?") == []


def test_the_fact_sheet_digest_is_stable() -> None:
    a = build_fact_sheet(market_inputs())
    b = build_fact_sheet(market_inputs())
    assert a.digest() == b.digest()
    assert a.subset(["F1"]).digest() != a.digest()


def test_fact_sheet_restates_stored_figures_rounded_for_display() -> None:
    built = build_fact_sheet(market_inputs())
    rendered = built.render()
    assert "[F1] Hours of history these facts cover: 24 hours" in rendered
    assert "Latest best price on MTNMobileMoney, buying USDT: 3801.50 UGX per USDT" in rendered
    assert (
        "Average hourly gross spread, buying on MTNMobileMoney and selling on airtelmoney: "
        "20.00 UGX per USDT" in rendered
    )
    sources = {s for f in built.facts for s in f.sources}
    assert "snapshot:41" in sources
    # Faithful commentary over the built sheet verifies.
    spread = next(f for f in built.facts if f.label.startswith("Average hourly gross spread"))
    text = f"The gross spread from MTN to Airtel averaged {spread.value} UGX [{spread.id}]."
    assert verify_output(text, built).status is VERIFIED
