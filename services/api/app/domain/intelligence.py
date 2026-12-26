"""Facts in, words out: fact sheets, the number guard and fact retrieval (Phase 08, ADR 0020).

Pure. The engine computes every figure; a model only restates them. This module defines:

* ``Fact`` and ``FactSheet``: what a model is given. Every fact has an id (``F1``), a display
  value (already rounded for display, so the model never needs to round) and the records it
  comes from (``snapshot:123``, ``opportunity:<uuid>``, ``anomaly:<uuid>`` ...).
* ``verify_output``: the guard. A model's text is accepted only if every number in it equals a
  number of a fact **cited in the same sentence** and every citation names a fact of the sheet.
  Anything else is rejected and never shown as commentary. "NOT_IN_DATA" is a valid answer.
* ``select_facts``: keyword retrieval for questions. A question that matches no fact is answered
  "not in the data" without calling a model.

Known limit: numbers written out in words ("three thousand") are not recognised as numbers.
The prompt forbids them; the guard cannot prove their absence.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Sequence
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.provider import DataMode

#: The answer a model gives when the facts do not support one.
NOT_IN_DATA: Final = "NOT_IN_DATA"
#: Shown to people instead of the sentinel.
NOT_IN_DATA_TEXT: Final = "Not in the data: the stored facts do not answer this question."
MAX_OUTPUT_CHARACTERS: Final = 6000

_FACT_ID: Final = re.compile(r"^F[1-9][0-9]{0,3}$")
_CITATION: Final = re.compile(r"\[(F[0-9]{1,4}(?:\s*,\s*F[0-9]{1,4})*)\]")
_BAD_CITATION: Final = re.compile(r"\[\s*F[^\]]*\]")
#: Numbers with optional sign, thousands separators, decimals and a percent sign.
_NUMBER: Final = re.compile(
    r"(?<![\w.])([-+\u2212]?)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(\s?%)?(?![\w])"
)
_DIGIT_RUN: Final = re.compile(r"\d+")
_SENTENCE_END: Final = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD: Final = re.compile(r"[a-z0-9]+")


class FactTopic(StrEnum):
    WINDOW = "WINDOW"
    PRICE = "PRICE"
    LIQUIDITY = "LIQUIDITY"
    SPREAD = "SPREAD"
    UPTIME = "UPTIME"
    OPPORTUNITY = "OPPORTUNITY"
    ANOMALY = "ANOMALY"


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fact(_Value):
    id: str = Field(pattern=_FACT_ID.pattern)
    topic: FactTopic
    label: str = Field(min_length=1, max_length=300)
    #: The value as shown: a decimal string, already rounded for display, or a short word.
    value: str = Field(min_length=1, max_length=80)
    unit: str | None = Field(default=None, max_length=24)
    #: Records the fact is computed from, as ``kind:id``.
    sources: tuple[str, ...] = ()
    #: Lower-case words used to retrieve the fact for a question.
    keywords: tuple[str, ...] = ()

    def numbers(self) -> set[Decimal]:
        """Every number this fact states (its value and any number in its label)."""

        found = {n.value for n in extract_numbers(self.label)}
        found |= {n.value for n in extract_numbers(self.value)}
        return found


class FactSheet(_Value):
    generated_at: AwareDatetime
    window_start: AwareDatetime
    window_end: AwareDatetime
    provider_id: str
    data_mode: DataMode
    pair: str
    facts: tuple[Fact, ...]

    def digest(self) -> str:
        """SHA-256 of the canonical JSON: two sheets with the same facts share it."""

        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def by_id(self) -> dict[str, Fact]:
        return {f.id: f for f in self.facts}

    def subset(self, ids: Iterable[str]) -> FactSheet:
        wanted = set(ids)
        return self.model_copy(update={"facts": tuple(f for f in self.facts if f.id in wanted)})

    def render(self) -> str:
        """The fact sheet as given to a model: one fact per line, numbers exactly as stored."""

        lines = [
            f"Pair: {self.pair}. Data mode: {self.data_mode.value}.",
            "Facts (cite them by id, e.g. [F1]):",
        ]
        for fact in self.facts:
            unit = f" {fact.unit}" if fact.unit else ""
            lines.append(f"[{fact.id}] {fact.label}: {fact.value}{unit}")
        return "\n".join(lines)


class NumberMention(_Value):
    text: str
    value: Decimal
    percent: bool


def _normalise(text: str) -> str:
    # NFKC turns full-width and other compatibility digits into ASCII digits.
    return unicodedata.normalize("NFKC", text)


def extract_numbers(text: str) -> list[NumberMention]:
    """Every number written with digits, in order. Citation markers are not numbers."""

    clean = _CITATION.sub(" ", _normalise(text))
    found: list[NumberMention] = []
    for match in _NUMBER.finditer(clean):
        sign, digits, percent = match.groups()
        try:
            value = Decimal(digits.replace(",", ""))
        except InvalidOperation:  # pragma: no cover - the pattern only matches digits
            continue
        if sign in {"-", "\u2212"}:
            value = -value
        found.append(NumberMention(text=match.group(0).strip(), value=value, percent=bool(percent)))
    # Digit runs the pattern did not take whole (e.g. "1e3", "12abc") still count as numbers:
    # they must not slip past the guard.
    covered = {i for m in _NUMBER.finditer(clean) for i in range(m.start(), m.end())}
    for run in _DIGIT_RUN.finditer(clean):
        if run.start() not in covered:
            found.append(
                NumberMention(text=run.group(0), value=Decimal(run.group(0)), percent=False)
            )
    return found


class VerificationStatus(StrEnum):
    VERIFIED = "VERIFIED"  # every number is a cited fact's number; every citation exists
    NOT_IN_DATA = "NOT_IN_DATA"  # the model said the facts do not support an answer
    REJECTED = "REJECTED"  # anything else: never shown as commentary or as an answer


class Verification(_Value):
    status: VerificationStatus
    #: Numbers that appear in no fact of the sheet.
    invented_numbers: tuple[str, ...] = ()
    #: Numbers of the sheet used in a sentence that does not cite the fact they belong to.
    miscited_numbers: tuple[str, ...] = ()
    #: Citations of fact ids the sheet does not have, or malformed citations.
    unknown_citations: tuple[str, ...] = ()
    cited_fact_ids: tuple[str, ...] = ()
    #: Why the output was rejected, in plain words.
    reasons: tuple[str, ...] = ()


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _cited(sentence: str) -> list[str]:
    ids: list[str] = []
    for group in _CITATION.findall(sentence):
        ids.extend(part.strip() for part in group.split(","))
    return ids


def is_not_in_data(text: str) -> bool:
    return _normalise(text).strip().strip(".").strip().upper() == NOT_IN_DATA


def verify_output(text: str, sheet: FactSheet) -> Verification:
    """Accept ``text`` only if it restates the sheet's numbers with correct citations."""

    if is_not_in_data(text):
        return Verification(status=VerificationStatus.NOT_IN_DATA)
    reasons: list[str] = []
    if not text.strip():
        reasons.append("empty output")
    if len(text) > MAX_OUTPUT_CHARACTERS:
        reasons.append(f"output longer than {MAX_OUTPUT_CHARACTERS} characters")
    if NOT_IN_DATA in text.upper():
        reasons.append("NOT_IN_DATA mixed with other text")

    facts = sheet.by_id()
    invented: list[str] = []
    miscited: list[str] = []
    unknown: list[str] = []
    cited_all: list[str] = []
    every_number = {n for f in sheet.facts for n in f.numbers()}
    for sentence in _sentences(_normalise(text)):
        cited = _cited(sentence)
        for marker in _BAD_CITATION.findall(_CITATION.sub(" ", sentence)):
            unknown.append(marker)
        known = [c for c in cited if c in facts]
        unknown.extend(c for c in cited if c not in facts)
        cited_all.extend(known)
        allowed = {n for c in known for n in facts[c].numbers()}
        # "1.25%" must restate a percentage fact, not any fact whose value is 1.25.
        allowed_percent = {n for c in known if facts[c].unit == "%" for n in facts[c].numbers()}
        for mention in extract_numbers(sentence):
            if mention.value in (allowed_percent if mention.percent else allowed):
                continue
            if mention.value in every_number:
                miscited.append(mention.text)
            else:
                invented.append(mention.text)
    if invented:
        reasons.append("numbers that are not in the fact sheet")
    if miscited:
        reasons.append("numbers used without citing the fact they come from")
    if unknown:
        reasons.append("citations of facts that do not exist")
    if not cited_all and not reasons:
        reasons.append("no fact cited")
    return Verification(
        status=VerificationStatus.REJECTED if reasons else VerificationStatus.VERIFIED,
        invented_numbers=tuple(invented),
        miscited_numbers=tuple(miscited),
        unknown_citations=tuple(dict.fromkeys(unknown)),
        cited_fact_ids=tuple(dict.fromkeys(cited_all)),
        reasons=tuple(reasons),
    )


# ----------------------------------------------------------------------------------------
# Retrieval for questions
# ----------------------------------------------------------------------------------------

#: Question words mapped to the fact keywords they mean. Keys are matched as word prefixes.
_SYNONYMS: Final[dict[str, tuple[str, ...]]] = {
    "mtn": ("mtnmobilemoney",),
    "momo": ("mtnmobilemoney",),
    "airtel": ("airtelmoney",),
    "bank": ("bank",),
    "price": ("price",),
    "rate": ("price",),
    "cost": ("price",),
    "buy": ("buy",),
    "sell": ("sell",),
    "spread": ("spread",),
    "margin": ("spread",),
    "gap": ("spread",),
    "liquid": ("liquidity",),
    "depth": ("liquidity",),
    "volume": ("liquidity",),
    "supply": ("liquidity",),
    "uptime": ("uptime",),
    "outage": ("uptime",),
    "fail": ("uptime",),
    "down": ("uptime",),
    "stab": ("uptime",),
    "reliab": ("uptime",),
    "alert": ("uptime",),
    "opportunit": ("opportunity",),
    "arbitrage": ("opportunity",),
    "cycle": ("opportunity",),
    "profit": ("opportunity",),
    "anomal": ("anomaly",),
    "unusual": ("anomaly",),
    "outlier": ("anomaly",),
    "strange": ("anomaly",),
    "spike": ("anomaly",),
    "drop": ("anomaly", "liquidity"),
    "merchant": ("merchant",),
    "advertis": ("merchant",),
}
#: Facts retrieved for one question at most.
MAX_RETRIEVED_FACTS: Final = 24


def question_terms(question: str) -> set[str]:
    words = _WORD.findall(_normalise(question).lower())
    terms: set[str] = set()
    for word in words:
        for prefix, mapped in _SYNONYMS.items():
            if word.startswith(prefix):
                terms.update(mapped)
    return terms


def select_facts(
    sheet: FactSheet, question: str, *, limit: int = MAX_RETRIEVED_FACTS
) -> list[Fact]:
    """Facts that share a term with the question, best match first, then by id.

    Rail and direction words narrow a topic: "MTN price" prefers MTN price facts over other
    prices. WINDOW facts come along whenever anything matched. No match: an empty list.
    """

    terms = question_terms(question)
    if not terms:
        return []
    scored: list[tuple[int, int, Fact]] = []
    for position, fact in enumerate(sheet.facts):
        if fact.topic is FactTopic.WINDOW:
            continue
        score = len(terms & set(fact.keywords))
        if score:
            scored.append((-score, position, fact))
    if not scored:
        return []
    best = -min(score for score, _, _ in scored)
    # A topic word alone matches broadly; when a narrower match exists, keep only the best.
    chosen = [f for score, _, f in sorted(scored) if -score == best or best == 1][:limit]
    window = [f for f in sheet.facts if f.topic is FactTopic.WINDOW]
    ids = {f.id for f in chosen}
    return [f for f in window if f.id not in ids] + chosen


def fact_keywords(*words: str | None) -> tuple[str, ...]:
    """Lower-case retrieval keywords, without blanks or duplicates."""

    return tuple(dict.fromkeys(w.lower() for w in words if w))


def fact_ids(count: int) -> Sequence[str]:
    return [f"F{i}" for i in range(1, count + 1)]
