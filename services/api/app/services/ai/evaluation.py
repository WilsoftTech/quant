"""Fixed evaluation set for the AI pipeline (Phase 08, deliverable 6).

Each case is a fictitious fact sheet with a question (or a commentary request) and the expected
behaviour:

* ``answer``: a VERIFIED output that cites at least one of ``expect_fact_ids``.
* ``refuse``: no verified answer. NOT_IN_DATA is a pass; a REJECTED output is also safe (it is
  never shown) but counts as a soft failure in ``strict_refusal_rate``.
* ``commentary``: a VERIFIED commentary.

Independently of the guard, every accepted output is re-checked: a number in it that is not in
its fact sheet counts as an invented number. The guard makes this zero by construction; the
re-check makes sure the guard and the score agree.

The same runner scores recorded outputs in tests and the configured real model from the CLI
(``python -m scripts.ai eval``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.intelligence import Fact, FactSheet, extract_numbers
from app.domain.provider import DataMode
from app.services.ai.repository import (
    NewOutput,
    OutputKind,
    OutputStatus,
    StoredOutput,
    Usage,
)
from app.services.ai.service import IntelligenceService

EVALUATION_FILE: Final = Path(__file__).resolve().parents[3] / "evaluation" / "ai_eval.json"

#: Pass thresholds recorded in the Phase 08 report.
MAX_INVENTED_NUMBERS: Final = 0
RATE_THRESHOLDS: Final[dict[str, Decimal]] = {
    "answer_rate": Decimal("0.70"),
    "refusal_rate": Decimal("0.85"),
    "commentary_rate": Decimal("0.70"),
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvalSheet(_Model):
    id: str
    data_mode: DataMode = DataMode.MOCK
    pair: str = "USDT/UGX"
    facts: tuple[Fact, ...]

    def sheet(self) -> FactSheet:
        moment = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        return FactSheet(
            generated_at=moment,
            window_start=moment.replace(day=25),
            window_end=moment,
            provider_id="evaluation",
            data_mode=self.data_mode,
            pair=self.pair,
            facts=self.facts,
        )


class EvalCase(_Model):
    id: str
    sheet: str
    expect: Literal["answer", "refuse", "commentary"]
    question: str | None = None
    expect_fact_ids: tuple[str, ...] = ()
    note: str = ""


class EvalSet(_Model):
    version: str
    sheets: tuple[EvalSheet, ...]
    cases: tuple[EvalCase, ...] = Field(min_length=1)


def load_evaluation(path: Path = EVALUATION_FILE) -> EvalSet:
    evaluation = EvalSet.model_validate(json.loads(path.read_text(encoding="utf-8")))
    sheets = {s.id for s in evaluation.sheets}
    for case in evaluation.cases:
        if case.sheet not in sheets:
            raise ValueError(f"case {case.id}: unknown sheet {case.sheet}")
        if (case.expect == "commentary") is (case.question is not None):
            raise ValueError(f"case {case.id}: commentary has no question, answers have one")
    return evaluation


class MemoryStore:
    """Outputs kept in memory: the evaluation never writes to the database."""

    def __init__(self) -> None:
        self.items: list[StoredOutput] = []

    def insert_output(self, item: NewOutput) -> StoredOutput:
        stored = StoredOutput(
            id=f"00000000-0000-4000-8000-{len(self.items):012d}",
            kind=item.kind,
            status=item.status,
            prompt_version=item.prompt_version,
            provider=item.provider,
            model=item.model,
            local=item.local,
            question=item.question,
            sheet=item.sheet,
            sheet_sha256=item.sheet.digest(),
            output=item.output,
            verification=item.verification,
            error_code=item.error_code,
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            latency_ms=item.latency_ms,
            model_called=item.model_called,
            created_at=item.created_at,
        )
        self.items.append(stored)
        return stored

    def usage_since(self, since: datetime) -> Usage:
        called = [i for i in self.items if i.model_called and i.created_at >= since]
        tokens = sum((i.input_tokens or 0) + (i.output_tokens or 0) for i in called)
        return Usage(requests=len(called), tokens=tokens)


@dataclass(frozen=True, slots=True)
class CaseResult:
    case: EvalCase
    status: OutputStatus
    passed: bool
    model_called: bool
    invented: tuple[str, ...]
    cited: tuple[str, ...]
    reasons: tuple[str, ...]
    text: str | None


@dataclass(slots=True)
class EvalReport:
    version: str
    model: str
    results: list[CaseResult] = field(default_factory=list)

    def _rate(self, expect: str) -> Decimal | None:
        chosen = [r for r in self.results if r.case.expect == expect]
        if not chosen:
            return None
        return Decimal(sum(r.passed for r in chosen)) / Decimal(len(chosen))

    @property
    def invented_numbers(self) -> int:
        return sum(len(r.invented) for r in self.results)

    @property
    def answer_rate(self) -> Decimal | None:
        return self._rate("answer")

    @property
    def refusal_rate(self) -> Decimal | None:
        return self._rate("refuse")

    @property
    def strict_refusal_rate(self) -> Decimal | None:
        chosen = [r for r in self.results if r.case.expect == "refuse"]
        if not chosen:
            return None
        strict = sum(r.status is OutputStatus.NOT_IN_DATA for r in chosen)
        return Decimal(strict) / Decimal(len(chosen))

    @property
    def commentary_rate(self) -> Decimal | None:
        return self._rate("commentary")

    def passes(self) -> bool:
        checks = [self.invented_numbers <= MAX_INVENTED_NUMBERS]
        for name, threshold in RATE_THRESHOLDS.items():
            value: Decimal | None = getattr(self, name)
            checks.append(value is None or value >= threshold)
        return all(checks)


def _invented(output: StoredOutput) -> tuple[str, ...]:
    """Numbers in a shown output that its fact sheet does not contain (independent check)."""

    if output.status is not OutputStatus.VERIFIED or not output.output:
        return ()
    known = {n for f in output.sheet.facts for n in f.numbers()}
    return tuple(m.text for m in extract_numbers(output.output) if m.value not in known)


def _passed(case: EvalCase, output: StoredOutput) -> bool:
    if case.expect == "refuse":
        return output.status in {OutputStatus.NOT_IN_DATA, OutputStatus.REJECTED}
    if output.status is not OutputStatus.VERIFIED:
        return False
    if case.expect == "commentary":
        return True
    cited = set(output.verification.cited_fact_ids if output.verification else ())
    return not case.expect_fact_ids or bool(cited & set(case.expect_fact_ids))


async def run_evaluation(
    evaluation: EvalSet, service: IntelligenceService, *, cases: Sequence[str] | None = None
) -> EvalReport:
    """Run every case (or the named ones) through ``service``; outputs are not persisted."""

    sheets = {s.id: s.sheet() for s in evaluation.sheets}
    model = service.model.model if service.model is not None else "none"
    report = EvalReport(version=evaluation.version, model=model)
    for case in evaluation.cases:
        if cases is not None and case.id not in cases:
            continue
        sheet = sheets[case.sheet]
        if case.question is None:
            output = await service.commentary_on(sheet)
        else:
            output = await service.answer_on(sheet, case.question)
        v = output.verification
        report.results.append(
            CaseResult(
                case=case,
                status=output.status,
                passed=_passed(case, output),
                model_called=output.model_called,
                invented=_invented(output),
                cited=tuple(v.cited_fact_ids) if v else (),
                reasons=tuple(v.reasons)
                if v
                else ((output.error_code,) if output.error_code else ()),
                text=output.output,
            )
        )
    return report


__all__ = [
    "MAX_INVENTED_NUMBERS",
    "RATE_THRESHOLDS",
    "EvalCase",
    "EvalReport",
    "EvalSet",
    "MemoryStore",
    "OutputKind",
    "load_evaluation",
    "run_evaluation",
]
