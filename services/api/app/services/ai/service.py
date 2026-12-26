"""AI market intelligence services (Phase 08, docs/decisions/0020, 0021).

* ``AnomalyService``: statistical detection (no model) of the last complete hour, on ingestion
  cycles. Deterministic and idempotent: an hour detected twice is stored once.
* ``IntelligenceService``: commentary and answers. Builds a fact sheet, calls the configured
  model within the daily caps and the timeout, checks the output with the number guard and
  stores the call, accepted or not. ``AI_ENABLED=false`` is a kill switch: no model exists and
  nothing else in the system depends on this service.

A model has no tools and no write access. Its output is stored and shown with an AI label; it
cannot trigger an alert, a trade, an opportunity change or a configuration change.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol
from zoneinfo import ZoneInfo

from anyio import to_thread

from app.core.config import Settings
from app.domain.anomaly import Anomaly, DetectorConfig, detect_anomalies
from app.domain.intelligence import (
    NOT_IN_DATA,
    FactSheet,
    Verification,
    VerificationStatus,
    select_facts,
    verify_output,
)
from app.domain.market import TradingPair
from app.domain.market_analytics import Bucket
from app.domain.provider import DataMode
from app.providers.ai.base import ModelError, ModelRequest, TextModel
from app.services.ai.facts import FactInputs, build_fact_sheet
from app.services.ai.prompts import (
    ANSWER_PROMPT_VERSION,
    COMMENTARY_PROMPT_VERSION,
    INSTRUCTIONS,
    answer_prompt,
    clean_question,
    commentary_prompt,
)
from app.services.ai.repository import (
    AIRepository,
    NewOutput,
    OutputKind,
    OutputStatus,
    StoredOutput,
    Usage,
)
from app.services.ingestion.repository import IngestionRepository

logger = logging.getLogger("app.ai")

Clock = Callable[[], datetime]
#: Retention runs at most this often.
PURGE_INTERVAL: Final = timedelta(hours=1)
#: Detection waits this long after an hour ends (plus the flush interval) for its snapshots.
DETECTION_GRACE: Final = timedelta(minutes=2)
#: Extra time allowed beyond the adapter's own timeout before a call is abandoned.
TIMEOUT_MARGIN_SECONDS: Final = 5.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def local_midnight(now: datetime, timezone: str) -> datetime:
    local = now.astimezone(ZoneInfo(timezone))
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def hour_start(now: datetime, timezone: str) -> datetime:
    local = now.astimezone(ZoneInfo(timezone))
    return local.replace(minute=0, second=0, microsecond=0)


class AIErrorCode(StrEnum):
    DISABLED = "AI_DISABLED"
    DAILY_REQUEST_CAP = "AI_DAILY_REQUEST_CAP"
    DAILY_TOKEN_CAP = "AI_DAILY_TOKEN_CAP"  # noqa: S105 - an error code, not a secret


class AIUnavailableError(Exception):
    def __init__(self, code: AIErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class OutputStore(Protocol):
    def insert_output(self, item: NewOutput) -> StoredOutput: ...

    def usage_since(self, since: datetime) -> Usage: ...


class FactGatherer(Protocol):
    def gather(self, now: datetime, window_hours: int) -> FactInputs: ...


@dataclass(frozen=True, slots=True)
class AIConfig:
    enabled: bool
    provider: str
    model: str | None
    window_hours: int
    max_output_tokens: int
    max_requests_per_day: int
    max_tokens_per_day: int
    commentary_interval_hours: int
    timeout_seconds: float
    timezone: str

    @classmethod
    def from_settings(cls, settings: Settings) -> AIConfig:
        return cls(
            enabled=settings.ai_enabled,
            provider=settings.ai_provider.value,
            model=settings.ai_model,
            window_hours=settings.ai_window_hours,
            max_output_tokens=settings.ai_max_output_tokens,
            max_requests_per_day=settings.ai_max_requests_per_day,
            max_tokens_per_day=settings.ai_max_tokens_per_day,
            commentary_interval_hours=settings.ai_commentary_interval_hours,
            timeout_seconds=settings.ai_request_timeout_seconds,
            timezone=settings.app_timezone,
        )


@dataclass(slots=True)
class IntelligenceState:
    last_commentary_at: datetime | None = None
    last_error: str | None = None
    calls: int = 0


class IntelligenceService:
    def __init__(
        self,
        config: AIConfig,
        *,
        model: TextModel | None,
        store: OutputStore | None,
        facts: FactGatherer | None,
        clock: Clock = _utc_now,
    ) -> None:
        self.config = config
        self.model = model
        self._store = store
        self._facts = facts
        self._clock = clock
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self.state = IntelligenceState()

    @property
    def enabled(self) -> bool:
        return (
            self.config.enabled
            and self.model is not None
            and self._store is not None
            and self._facts is not None
        )

    def _require(self) -> tuple[TextModel, OutputStore]:
        if not self.config.enabled or self.model is None or self._store is None:
            raise AIUnavailableError(
                AIErrorCode.DISABLED, "AI is disabled (AI_ENABLED=false) or not configured."
            )
        return self.model, self._store

    async def usage_today(self) -> Usage | None:
        if self._store is None:
            return None
        store = self._store
        since = local_midnight(self._clock(), self.config.timezone)
        return await to_thread.run_sync(lambda: store.usage_since(since))

    async def fact_sheet(self, now: datetime | None = None) -> FactSheet:
        self._require()
        facts = self._facts
        if facts is None:
            raise AIUnavailableError(AIErrorCode.DISABLED, "No fact storage is configured.")
        moment = now or self._clock()
        inputs = await to_thread.run_sync(lambda: facts.gather(moment, self.config.window_hours))
        return build_fact_sheet(inputs)

    async def commentary(self, *, now: datetime | None = None) -> StoredOutput:
        return await self.commentary_on(await self.fact_sheet(now))

    async def ask(self, question: str, *, now: datetime | None = None) -> StoredOutput:
        text = clean_question(question)
        return await self.answer_on(await self.fact_sheet(now), text)

    async def commentary_on(self, sheet: FactSheet) -> StoredOutput:
        """Commentary on a given fact sheet (the evaluation set uses this directly)."""

        return await self._generate(
            kind=OutputKind.COMMENTARY,
            version=COMMENTARY_PROMPT_VERSION,
            sheet=sheet,
            question=None,
            prompt=commentary_prompt(sheet),
        )

    async def answer_on(self, sheet: FactSheet, question: str) -> StoredOutput:
        """Answer from the facts of ``sheet`` that match the question; none: not in the data."""

        text = clean_question(question)
        relevant = select_facts(sheet, text)
        if not relevant:
            # Nothing in the data matches: answer without calling a model.
            return await self._save(
                kind=OutputKind.ANSWER,
                version=ANSWER_PROMPT_VERSION,
                sheet=sheet.subset(()),
                question=text,
                status=OutputStatus.NOT_IN_DATA,
                output=NOT_IN_DATA,
                verification=Verification(status=VerificationStatus.NOT_IN_DATA),
                called=False,
            )
        subset = sheet.subset(f.id for f in relevant)
        return await self._generate(
            kind=OutputKind.ANSWER,
            version=ANSWER_PROMPT_VERSION,
            sheet=subset,
            question=text,
            prompt=answer_prompt(subset, text),
        )

    async def _generate(
        self,
        *,
        kind: OutputKind,
        version: str,
        sheet: FactSheet,
        question: str | None,
        prompt: str,
    ) -> StoredOutput:
        model, store = self._require()
        async with self._lock:
            since = local_midnight(self._clock(), self.config.timezone)
            usage = await to_thread.run_sync(lambda: store.usage_since(since))
            cap: AIErrorCode | None = None
            if usage.requests >= self.config.max_requests_per_day:
                cap = AIErrorCode.DAILY_REQUEST_CAP
            elif usage.tokens >= self.config.max_tokens_per_day:
                cap = AIErrorCode.DAILY_TOKEN_CAP
            if cap is not None:
                logger.warning("ai daily cap reached", extra={"cap": cap.value})
                return await self._save(
                    kind=kind,
                    version=version,
                    sheet=sheet,
                    question=question,
                    status=OutputStatus.FAILED,
                    error=cap.value,
                    called=False,
                )
            request = ModelRequest(
                instructions=INSTRUCTIONS,
                prompt=prompt,
                max_output_tokens=self.config.max_output_tokens,
            )
            started = time.perf_counter()
            self.state.calls += 1
            try:
                async with asyncio.timeout(self.config.timeout_seconds + TIMEOUT_MARGIN_SECONDS):
                    reply = await model.complete(request)
            except (ModelError, TimeoutError) as exc:
                code = exc.code.value if isinstance(exc, ModelError) else "AI_TIMEOUT"
                self.state.last_error = code
                logger.warning(
                    "ai model call failed",
                    extra={"provider": model.provider, "model": model.model, "error_code": code},
                )
                return await self._save(
                    kind=kind,
                    version=version,
                    sheet=sheet,
                    question=question,
                    status=OutputStatus.FAILED,
                    error=code,
                    called=True,
                    latency_ms=_elapsed_ms(started),
                )
            verification = verify_output(reply.text, sheet)
            self.state.last_error = None
            logger.info(
                "ai output generated",
                extra={
                    "kind": kind.value,
                    "provider": model.provider,
                    "model": reply.model,
                    "status": verification.status.value,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                },
            )
            return await self._save(
                kind=kind,
                version=version,
                sheet=sheet,
                question=question,
                status=OutputStatus.of(verification),
                output=reply.text[:8000],
                verification=verification,
                called=True,
                model_name=reply.model,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                latency_ms=_elapsed_ms(started),
            )

    async def _save(
        self,
        *,
        kind: OutputKind,
        version: str,
        sheet: FactSheet,
        question: str | None,
        status: OutputStatus,
        called: bool,
        output: str | None = None,
        verification: Verification | None = None,
        error: str | None = None,
        model_name: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: int | None = None,
    ) -> StoredOutput:
        model, store = self._require()
        item = NewOutput(
            kind=kind,
            status=status,
            prompt_version=version,
            provider=model.provider,
            model=(model_name or model.model)[:100],
            local=model.local,
            question=question,
            sheet=sheet,
            output=output,
            verification=verification,
            error_code=error,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            model_called=called,
            created_at=self._clock(),
        )
        return await to_thread.run_sync(lambda: store.insert_output(item))

    # --- scheduled commentary ----------------------------------------------------------
    def commentary_due(self, now: datetime) -> bool:
        interval = self.config.commentary_interval_hours
        if not self.enabled or not interval:
            return False
        last = self.state.last_commentary_at
        return last is None or now - last >= timedelta(hours=interval)

    async def on_cycle(self) -> None:
        """Ingestion listener: start a commentary in the background when one is due.

        The model call never runs inside the ingestion cycle, so a slow model cannot delay
        market data.
        """

        now = self._clock()
        if self._task is not None and not self._task.done():
            return
        if not self.commentary_due(now):
            return
        self.state.last_commentary_at = now
        self._task = asyncio.create_task(self._scheduled(), name="ai-commentary")

    async def _scheduled(self) -> None:
        try:
            await self.commentary()
        except AIUnavailableError:
            pass
        except Exception:  # a background job must never take the process down
            logger.exception("scheduled ai commentary failed")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# ----------------------------------------------------------------------------------------
# Anomaly detection
# ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnomalyConfig:
    enabled: bool
    detector: DetectorConfig
    flush_interval_seconds: int
    timezone: str
    output_retention_days: int
    anomaly_retention_days: int

    @classmethod
    def from_settings(cls, settings: Settings) -> AnomalyConfig:
        return cls(
            enabled=settings.anomaly_detection_enabled,
            detector=DetectorConfig(
                threshold=settings.anomaly_threshold,
                baseline=timedelta(days=settings.anomaly_baseline_days),
            ),
            flush_interval_seconds=settings.ingestion_flush_interval_seconds,
            timezone=settings.app_timezone,
            output_retention_days=settings.ai_output_retention_days,
            anomaly_retention_days=settings.anomaly_retention_days,
        )


@dataclass(frozen=True, slots=True)
class DetectionResult:
    target: datetime
    found: tuple[Anomaly, ...]
    stored: int


@dataclass(slots=True)
class AnomalyState:
    last_target: datetime | None = None
    last_purge_at: datetime | None = None
    detected: int = 0
    last_error: str | None = None


class AnomalyDetector:
    """Detection over storage (blocking). Shared by the service and the CLI."""

    def __init__(
        self,
        *,
        ingestion: IngestionRepository,
        ai: AIRepository,
        provider_id: str,
        data_mode: DataMode,
        pair: TradingPair,
        methods: tuple[str, ...],
        config: DetectorConfig,
        timezone: str,
    ) -> None:
        self._ingestion = ingestion
        self._ai = ai
        self.provider_id = provider_id
        self.data_mode = data_mode
        self.pair = pair
        self.methods = methods
        self.config = config
        self.timezone = timezone

    def detect_hour(self, target: datetime, *, now: datetime) -> DetectionResult:
        since = target - self.config.baseline
        origin = datetime(2000, 1, 1, tzinfo=ZoneInfo(self.timezone))
        hourly = self._ingestion.bucketed_history(
            provider_id=self.provider_id,
            pair=self.pair,
            payment_method_ids=self.methods,
            since=since,
            span=Bucket.HOUR.span,
            origin=origin,
        )
        shares = self._ai.merchant_shares(
            provider_id=self.provider_id,
            pair=self.pair,
            payment_method_ids=self.methods,
            since=since,
            span=Bucket.HOUR.span,
            origin=origin,
        )
        target_utc = target.astimezone(UTC)
        found = detect_anomalies(
            [b for b in hourly if b.start < target_utc + timedelta(hours=1)],
            target=target_utc,
            methods=self.methods,
            merchant_shares=[s for s in shares if s.start < target_utc + timedelta(hours=1)],
            config=self.config,
        )
        stored = self._ai.insert_anomalies(
            found,
            provider_id=self.provider_id,
            data_mode=self.data_mode,
            pair=self.pair,
            threshold=self.config.threshold,
            detected_at=now,
        )
        return DetectionResult(target=target_utc, found=tuple(found), stored=stored)


class AnomalyService:
    def __init__(
        self,
        config: AnomalyConfig,
        *,
        detector: AnomalyDetector | None,
        repository: AIRepository | None,
        clock: Clock = _utc_now,
    ) -> None:
        self.config = config
        self._detector = detector
        self._repository = repository
        self._clock = clock
        self.state = AnomalyState()

    @property
    def enabled(self) -> bool:
        return self.config.enabled and self._detector is not None

    def due_target(self, now: datetime) -> datetime | None:
        """Start of the newest hour whose snapshots are all stored, if not yet detected."""

        settle = timedelta(seconds=self.config.flush_interval_seconds) + DETECTION_GRACE
        target = hour_start(now - settle, self.config.timezone) - timedelta(hours=1)
        if self.state.last_target is not None and target <= self.state.last_target:
            return None
        return target

    async def on_cycle(self) -> None:
        now = self._clock()
        await self._purge_if_due(now)
        detector = self._detector
        if not self.enabled or detector is None:
            return
        target = self.due_target(now)
        if target is None:
            return
        try:
            result = await to_thread.run_sync(lambda: detector.detect_hour(target, now=now))
        except Exception as exc:
            self.state.last_error = type(exc).__name__
            logger.warning("anomaly detection failed", extra={"error_class": type(exc).__name__})
            return
        self.state.last_target = target
        self.state.last_error = None
        self.state.detected += result.stored
        if result.found:
            logger.info(
                "anomalies detected",
                extra={
                    "hour": target.isoformat(),
                    "found": len(result.found),
                    "new": result.stored,
                },
            )

    async def _purge_if_due(self, now: datetime) -> None:
        repository = self._repository
        last = self.state.last_purge_at
        if repository is None or (last is not None and now - last < PURGE_INTERVAL):
            return
        self.state.last_purge_at = now
        outputs_before = now - timedelta(days=self.config.output_retention_days)
        anomalies_before = now - timedelta(days=self.config.anomaly_retention_days)
        try:
            outputs, anomalies = await to_thread.run_sync(
                lambda: repository.purge(
                    outputs_before=outputs_before, anomalies_before=anomalies_before
                )
            )
        except Exception as exc:
            logger.warning("ai retention failed", extra={"error_class": type(exc).__name__})
            return
        if outputs or anomalies:
            logger.info("ai retention", extra={"outputs": outputs, "anomalies": anomalies})
