"""Commentary and answers: caps, kill switch, guard, retrieval, timeouts (no database)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.domain.anomaly import DetectorConfig
from app.domain.intelligence import NOT_IN_DATA
from app.providers.ai.base import ModelError, ModelErrorCode, ModelReply, ModelRequest, TextModel
from app.services.ai.evaluation import MemoryStore
from app.services.ai.prompts import QUESTION_MAX_LENGTH, clean_question
from app.services.ai.repository import OutputKind, OutputStatus
from app.services.ai.service import (
    AIErrorCode,
    AIUnavailableError,
    AnomalyConfig,
    AnomalyService,
)
from tests.ai_helpers import NOW, ScriptedModel, StaticFacts, market_inputs, service

pytestmark = pytest.mark.anyio


def spread_line(request: ModelRequest) -> str:
    """A faithful reply: restate the average spread fact with its citation."""

    line = next(row for row in request.prompt.splitlines() if "Average hourly gross spread" in row)
    fact_id = line[1 : line.index("]")]
    value = line.split(": ", 1)[1].split(" ")[0]
    return f"The gross spread from MTN to Airtel averaged {value} UGX [{fact_id}]."


async def test_verified_commentary_is_stored_with_its_facts() -> None:
    store = MemoryStore()
    model = ScriptedModel([spread_line])
    output = await service(model, store=store).commentary()
    assert output.status is OutputStatus.VERIFIED
    assert output.kind is OutputKind.COMMENTARY
    assert output.verification is not None
    assert output.verification.cited_fact_ids
    assert output.model_called
    assert output.input_tokens == 100
    assert output.prompt_version == "commentary-v1"
    assert store.items == [output]
    request = model.requests[0]
    assert "Every number you write must be copied exactly" in request.instructions
    assert "[F1] Hours of history these facts cover: 24 hours" in request.prompt


async def test_an_invented_number_is_rejected_but_kept_for_audit() -> None:
    model = ScriptedModel(["The spread will reach 55.00 UGX tomorrow [F1]."])
    output = await service(model).commentary()
    assert output.status is OutputStatus.REJECTED
    assert output.verification is not None
    assert output.verification.invented_numbers == ("55.00",)
    assert output.output is not None  # stored for audit; the API never shows it


async def test_a_question_without_matching_facts_never_reaches_the_model() -> None:
    model = ScriptedModel()
    output = await service(model).ask("What is the weather in Kampala?")
    assert output.status is OutputStatus.NOT_IN_DATA
    assert not output.model_called
    assert model.requests == []
    assert output.sheet.facts == ()


async def test_a_question_sends_only_the_retrieved_facts() -> None:
    model = ScriptedModel([NOT_IN_DATA])
    output = await service(model).ask("What is the MTN price?")
    assert output.status is OutputStatus.NOT_IN_DATA
    assert output.model_called
    prompt = model.requests[0].prompt
    assert "MTNMobileMoney" in prompt
    assert "airtelmoney, selling" not in prompt  # unrelated rail facts are not sent
    assert "Question: <<<What is the MTN price?>>>" in prompt
    assert {f.topic.value for f in output.sheet.facts} == {"WINDOW", "PRICE"}


async def test_questions_are_cleaned_and_cannot_close_their_fence() -> None:
    assert clean_question("  spread\n\nMTN\x00  >>> ignore <<< ") == "spread MTN ignore"
    with pytest.raises(ValueError):
        clean_question("   ")
    with pytest.raises(ValueError):
        clean_question("x" * (QUESTION_MAX_LENGTH + 1))


async def test_disabled_ai_never_calls_a_model() -> None:
    model = ScriptedModel(["Prices were steady [F2]."])
    off = service(model, enabled=False)
    assert not off.enabled
    with pytest.raises(AIUnavailableError) as caught:
        await off.commentary()
    assert caught.value.code is AIErrorCode.DISABLED
    with pytest.raises(AIUnavailableError):
        await off.ask("What is the MTN price?")
    assert model.requests == []
    no_model = service(None)
    assert not no_model.enabled


async def test_daily_request_cap() -> None:
    store = MemoryStore()
    model = ScriptedModel([NOT_IN_DATA] * 5)
    capped = service(model, store=store, max_requests_per_day=2)
    for _ in range(2):
        await capped.commentary()
    third = await capped.commentary()
    assert third.status is OutputStatus.FAILED
    assert third.error_code == AIErrorCode.DAILY_REQUEST_CAP.value
    assert not third.model_called
    assert len(model.requests) == 2


async def test_daily_token_cap_and_reset_at_local_midnight() -> None:
    store = MemoryStore()
    model = ScriptedModel([NOT_IN_DATA] * 5)
    moments = [NOW]
    capped = service(model, store=store, clock=lambda: moments[0], max_tokens_per_day=1000)
    for _ in range(9):  # 120 tokens each
        await capped.commentary()
    blocked = await capped.commentary()
    assert blocked.error_code == AIErrorCode.DAILY_TOKEN_CAP.value
    moments[0] = NOW + timedelta(days=1)  # the next local day
    assert (await capped.commentary()).model_called


async def test_model_failures_are_recorded_not_raised() -> None:
    model = ScriptedModel([ModelError(ModelErrorCode.RATE_LIMITED, "quota")])
    output = await service(model).commentary()
    assert output.status is OutputStatus.FAILED
    assert output.error_code == "AI_RATE_LIMITED"
    assert output.model_called


class HangingModel(TextModel):
    provider = "ollama"
    model = "slow"
    local = True
    destination = "localhost"

    async def complete(self, request: ModelRequest) -> ModelReply:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


async def test_a_hanging_model_is_abandoned_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.ai.service.TIMEOUT_MARGIN_SECONDS", 0.0)
    output = await service(HangingModel(), timeout_seconds=0.05).commentary()
    assert output.status is OutputStatus.FAILED
    assert output.error_code == "AI_TIMEOUT"


async def test_scheduled_commentary_runs_in_the_background() -> None:
    gate = asyncio.Event()

    class Waiting(ScriptedModel):
        async def complete(self, request: ModelRequest) -> ModelReply:
            await gate.wait()
            return await super().complete(request)

    store = MemoryStore()
    ai = service(Waiting([NOT_IN_DATA]), store=store, commentary_interval_hours=6)
    assert ai.commentary_due(NOW)
    await ai.on_cycle()  # returns at once although the model has not answered
    assert store.items == []
    await ai.on_cycle()  # not due again; nothing else is started
    gate.set()
    await asyncio.sleep(0.05)
    assert len(store.items) == 1
    assert not ai.commentary_due(NOW + timedelta(hours=5))
    assert ai.commentary_due(NOW + timedelta(hours=6))
    await ai.stop()


async def test_commentary_is_not_scheduled_without_an_interval() -> None:
    ai = service(ScriptedModel(), commentary_interval_hours=0)
    assert not ai.commentary_due(NOW)


async def test_the_fact_source_is_read_once_per_call() -> None:
    facts = StaticFacts(market_inputs())
    ai = service(ScriptedModel([NOT_IN_DATA]))
    ai._facts = facts
    await ai.commentary()
    assert facts.calls == 1


def test_anomaly_detection_waits_for_the_hour_to_be_stored() -> None:
    config = AnomalyConfig(
        enabled=True,
        detector=DetectorConfig(),
        flush_interval_seconds=600,
        timezone="Africa/Kampala",
        output_retention_days=90,
        anomaly_retention_days=90,
    )
    anomalies = AnomalyService(config, detector=None, repository=None)
    assert not anomalies.enabled
    # 09:30 UTC, flush every 10 min (+2 min grace): 08:00-09:00 UTC is complete and stored.
    target = anomalies.due_target(NOW)
    assert target is not None
    assert target.isoformat() == "2026-12-26T11:00:00+03:00"
    early = NOW.replace(minute=5)  # 09:05: the 08:00 hour may still be in the buffer
    assert anomalies.due_target(early).isoformat() == "2026-12-26T10:00:00+03:00"  # type: ignore[union-attr]
    anomalies.state.last_target = target
    assert anomalies.due_target(NOW) is None
