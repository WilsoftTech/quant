"""Test doubles for the AI pipeline: a scripted model, in-memory facts. Test code only."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.intelligence import Fact, FactSheet, FactTopic
from app.domain.market import TradeDirection, TradingPair
from app.domain.market_analytics import SeriesBucket
from app.domain.provider import DataMode
from app.providers.ai.base import ModelError, ModelReply, ModelRequest, TextModel
from app.services.ai.evaluation import MemoryStore
from app.services.ai.facts import FactInputs
from app.services.ai.repository import LatestPrice
from app.services.ai.service import AIConfig, IntelligenceService

NOW = datetime(2026, 12, 26, 9, 30, tzinfo=UTC)
PAIR = TradingPair(asset="USDT", fiat="UGX")
BUY = TradeDirection.USER_BUYS_ASSET
SELL = TradeDirection.USER_SELLS_ASSET

Reply = str | ModelError | Callable[[ModelRequest], str]


class ScriptedModel(TextModel):
    """Answers from a list (in order) or a function of the request. Records every request."""

    provider = "ollama"
    local = True
    destination = "localhost:11434"

    def __init__(self, replies: Sequence[Reply] = (), *, model: str = "scripted-model") -> None:
        self.model = model
        self.replies = list(replies)
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        reply = self.replies.pop(0) if self.replies else "NOT_IN_DATA"
        if isinstance(reply, ModelError):
            raise reply
        text = reply(request) if callable(reply) else reply
        return ModelReply(text=text, input_tokens=100, output_tokens=20, model=self.model)


class StaticFacts:
    def __init__(self, inputs: FactInputs) -> None:
        self.inputs = inputs
        self.calls = 0

    def gather(self, now: datetime, window_hours: int) -> FactInputs:
        self.calls += 1
        return self.inputs


def config(**overrides: object) -> AIConfig:
    values: dict[str, object] = {
        "enabled": True,
        "provider": "ollama",
        "model": "scripted-model",
        "window_hours": 24,
        "max_output_tokens": 400,
        "max_requests_per_day": 50,
        "max_tokens_per_day": 200_000,
        "commentary_interval_hours": 0,
        "timeout_seconds": 5.0,
        "timezone": "Africa/Kampala",
    }
    values.update(overrides)
    return AIConfig(**values)  # type: ignore[arg-type]


def bucket(
    method: str,
    direction: TradeDirection,
    start: datetime,
    price: str | None,
    *,
    liquidity: str | None = "1000",
    samples: int = 60,
    failed: int = 0,
) -> SeriesBucket:
    value = Decimal(price) if price is not None else None
    return SeriesBucket(
        payment_method_id=method,
        direction=direction,
        start=start,
        samples=samples,
        failed=failed,
        priced=samples - failed if value is not None else 0,
        best_min=value,
        best_max=value,
        best_avg=value,
        liquidity_avg=Decimal(liquidity) if liquidity is not None else None,
    )


def market_inputs(now: datetime = NOW) -> FactInputs:
    """Two rails over 24 hours: MTN to buy, Airtel to sell, a steady positive spread."""

    hours = [now.replace(minute=0) - timedelta(hours=h) for h in range(24, 0, -1)]
    hourly = [bucket("MTNMobileMoney", BUY, h, "3800") for h in hours]
    hourly += [bucket("airtelmoney", SELL, h, "3820", liquidity="500") for h in hours]
    latest = [
        LatestPrice(41, "MTNMobileMoney", BUY, now, Decimal("3801.5"), Decimal("1200.25"), 9),
        LatestPrice(42, "airtelmoney", SELL, now, Decimal("3819"), Decimal("480"), 7),
    ]
    return FactInputs(
        now=now,
        window_hours=24,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        pair=PAIR,
        methods=("MTNMobileMoney", "airtelmoney"),
        timezone="Africa/Kampala",
        hourly=hourly,
        latest=latest,
        opportunities=[],
        anomalies=[],
        alerts_opened=[],
    )


def service(
    model: TextModel | None,
    *,
    inputs: FactInputs | None = None,
    store: MemoryStore | None = None,
    clock: Callable[[], datetime] = lambda: NOW,
    **overrides: object,
) -> IntelligenceService:
    return IntelligenceService(
        config(**overrides),
        model=model,
        store=store if store is not None else MemoryStore(),
        facts=StaticFacts(inputs or market_inputs()),
        clock=clock,
    )


def sheet(*facts: tuple[str, FactTopic, str, str, str | None]) -> FactSheet:
    """A sheet from (id, topic, label, value, unit) tuples."""

    return FactSheet(
        generated_at=NOW,
        window_start=NOW - timedelta(hours=24),
        window_end=NOW,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        pair="USDT/UGX",
        facts=tuple(
            Fact(
                id=i,
                topic=t,
                label=label,
                value=v,
                unit=u,
                sources=(f"snapshot:{n}",),
                keywords=(t.value.lower(),),
            )
            for n, (i, t, label, v, u) in enumerate(facts, start=1)
        ),
    )
