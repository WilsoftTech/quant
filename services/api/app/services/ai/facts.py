"""Fact sheets from stored data (Phase 08, docs/decisions/0020).

``gather`` reads what the engine already computed; ``build_fact_sheet`` (pure) turns it into
numbered facts, each rounded for display and linked to the records it comes from.

What goes in: aggregated market figures per rail (prices, visible quantity, uptime), gross
spreads per rail pair, open opportunities (gross spread and labels only), anomalies and provider
alerts. What never goes in: advertiser keys or nicknames, advertisement ids, the operator's
ledger, balances or any personal data, and net profit figures (a stored net figure may no longer
pass the profitability gate; only the live engine may show one).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final
from zoneinfo import ZoneInfo

from app.domain.anomaly import AnomalyKind
from app.domain.intelligence import Fact, FactSheet, FactTopic, fact_keywords
from app.domain.market import TradeDirection, TradingPair
from app.domain.market_analytics import Bucket, SeriesBucket, market_analytics
from app.domain.precision import quantize, ratio_to_percent
from app.domain.provider import DataMode
from app.services.ai.repository import AIRepository, LatestPrice, OpenOpportunity, StoredAnomaly
from app.services.ingestion.repository import IngestionRepository

#: Display precision of facts: the model is never asked to round.
PRICE_DECIMALS: Final = 2
QUANTITY_DECIMALS: Final = 2
SCORE_DECIMALS: Final = 1
MAX_OPPORTUNITY_FACTS: Final = 5
MAX_ANOMALY_FACTS: Final = 10

_DIRECTION_WORDS: Final = {
    TradeDirection.USER_BUYS_ASSET: ("buying", "buy"),
    TradeDirection.USER_SELLS_ASSET: ("selling", "sell"),
}
_ANOMALY_WORDS: Final = {
    AnomalyKind.PRICE_OUTLIER: ("unusual average best price", "price"),
    AnomalyKind.SPREAD_OUTLIER: ("unusual gross spread", "spread"),
    AnomalyKind.LIQUIDITY_DROP: ("drop in visible quantity", "liquidity"),
    AnomalyKind.PROVIDER_INSTABILITY: ("unusual share of failed polls", "uptime"),
    AnomalyKind.MERCHANT_SHARE_SHIFT: ("unusual share of merchant advertisements", "merchant"),
}


@dataclass(frozen=True, slots=True)
class FactInputs:
    now: datetime
    window_hours: int
    provider_id: str
    data_mode: DataMode
    pair: TradingPair
    methods: tuple[str, ...]
    timezone: str
    hourly: Sequence[SeriesBucket]
    latest: Sequence[LatestPrice]
    opportunities: Sequence[OpenOpportunity]
    anomalies: Sequence[StoredAnomaly]
    alerts_opened: Sequence[datetime]


def _fixed(value: Decimal, decimals: int) -> str:
    return format(quantize(value, decimals, ROUND_HALF_EVEN), "f")


def _percent(ratio: Decimal) -> str:
    return format(ratio_to_percent(ratio), "f")


def _side(direction: TradeDirection, asset: str) -> str:
    return f"{_DIRECTION_WORDS[direction][0]} {asset}"


class _Facts:
    def __init__(self) -> None:
        self.items: list[Fact] = []

    def add(
        self,
        topic: FactTopic,
        label: str,
        value: str,
        unit: str | None,
        *,
        sources: Sequence[str] = (),
        keywords: Sequence[str | None] = (),
    ) -> None:
        self.items.append(
            Fact(
                id=f"F{len(self.items) + 1}",
                topic=topic,
                label=label,
                value=value,
                unit=unit,
                sources=tuple(sources),
                keywords=fact_keywords(topic.value, *keywords),
            )
        )


def build_fact_sheet(inputs: FactInputs) -> FactSheet:
    """Numbered facts in a fixed order: window, rails, spreads, opportunities, anomalies."""

    pair = inputs.pair
    fiat, asset = pair.fiat, pair.asset
    start = inputs.now - timedelta(hours=inputs.window_hours)
    stats = market_analytics(
        [b for b in inputs.hourly if b.start >= start],
        methods=inputs.methods,
        alerts_opened=[a for a in inputs.alerts_opened if a >= start],
        timezone=inputs.timezone,
    )
    window_source = f"analytics:{inputs.provider_id}:{inputs.window_hours}h"
    facts = _Facts()
    facts.add(
        FactTopic.WINDOW,
        "Hours of history these facts cover",
        str(inputs.window_hours),
        "hours",
        sources=[window_source],
    )

    latest = {(p.payment_method_id, p.direction): p for p in inputs.latest}
    for rail in stats.rails:
        method, direction = rail.payment_method_id, rail.direction
        words: tuple[str | None, ...] = (method, _DIRECTION_WORDS[direction][1])
        side = _side(direction, asset)
        quote = latest.get((method, direction))
        if quote is not None and quote.best_price is not None:
            facts.add(
                FactTopic.PRICE,
                f"Latest best price on {method}, {side}",
                _fixed(quote.best_price, PRICE_DECIMALS),
                f"{fiat} per {asset}",
                sources=[f"snapshot:{quote.snapshot_id}"],
                keywords=words,
            )
        if rail.best_avg is not None:
            facts.add(
                FactTopic.PRICE,
                f"Average best price on {method}, {side}, over the window",
                _fixed(rail.best_avg, PRICE_DECIMALS),
                f"{fiat} per {asset}",
                sources=[window_source],
                keywords=words,
            )
        if quote is not None and quote.total_available_quantity is not None:
            facts.add(
                FactTopic.LIQUIDITY,
                f"Latest visible quantity on {method}, {side}",
                _fixed(quote.total_available_quantity, QUANTITY_DECIMALS),
                asset,
                sources=[f"snapshot:{quote.snapshot_id}"],
                keywords=words,
            )
        if rail.liquidity_avg is not None:
            facts.add(
                FactTopic.LIQUIDITY,
                f"Average visible quantity on {method}, {side}, over the window",
                _fixed(rail.liquidity_avg, QUANTITY_DECIMALS),
                asset,
                sources=[window_source],
                keywords=words,
            )
        if rail.uptime_ratio is not None:
            facts.add(
                FactTopic.UPTIME,
                f"Share of successful polls on {method}, {side}",
                _percent(rail.uptime_ratio),
                "%",
                sources=[window_source],
                keywords=words,
            )
    facts.add(
        FactTopic.UPTIME,
        "Provider alerts opened in the window",
        str(sum(d.alerts_opened for d in stats.uptime)),
        None,
        sources=[f"alerts:{inputs.provider_id}"],
        keywords=("alert",),
    )

    for spread in stats.pairs:
        if not spread.hours or spread.spread_avg is None or spread.spread_max is None:
            continue
        rails = f"buying on {spread.buy_method} and selling on {spread.sell_method}"
        pair_words: tuple[str | None, ...] = (spread.buy_method, spread.sell_method, "buy", "sell")
        source = [f"{window_source}:{spread.buy_method}>{spread.sell_method}"]
        facts.add(
            FactTopic.SPREAD,
            f"Average hourly gross spread, {rails}",
            _fixed(spread.spread_avg, PRICE_DECIMALS),
            f"{fiat} per {asset}",
            sources=source,
            keywords=pair_words,
        )
        facts.add(
            FactTopic.SPREAD,
            f"Highest hourly gross spread, {rails}",
            _fixed(spread.spread_max, PRICE_DECIMALS),
            f"{fiat} per {asset}",
            sources=source,
            keywords=pair_words,
        )
        facts.add(
            FactTopic.SPREAD,
            f"Hours with a positive gross spread, {rails}",
            f"{spread.positive_hours} of {spread.hours}",
            "hours",
            sources=source,
            keywords=pair_words,
        )

    opportunities = list(inputs.opportunities)
    facts.add(
        FactTopic.OPPORTUNITY,
        "Open opportunities (gross, before costs unless verified)",
        str(len(opportunities)),
        None,
        sources=[f"opportunities:{inputs.provider_id}"],
    )
    for item in opportunities[:MAX_OPPORTUNITY_FACTS]:
        facts.add(
            FactTopic.OPPORTUNITY,
            f"Open opportunity buying on {item.buy_method} and selling on "
            f"{item.sell_method} ({item.state.lower()}, {item.profitability.lower()}), "
            "gross spread",
            _percent(item.gross_spread_ratio),
            "%",
            sources=[f"opportunity:{item.id}"],
            keywords=(item.buy_method, item.sell_method, "spread"),
        )

    anomalies = [a for a in inputs.anomalies if a.anomaly.bucket_start >= start]
    facts.add(
        FactTopic.ANOMALY,
        "Anomalies detected in the window",
        str(len(anomalies)),
        None,
        sources=[f"anomalies:{inputs.provider_id}"],
    )
    ranked = sorted(anomalies, key=lambda a: (-abs(a.anomaly.score), a.anomaly.key))
    for stored in ranked[:MAX_ANOMALY_FACTS]:
        a = stored.anomaly
        what, word = _ANOMALY_WORDS[a.kind]
        if a.direction is not None:
            where = f"on {a.payment_method_id}, {_side(a.direction, asset)}"
            words = (
                a.payment_method_id,
                _DIRECTION_WORDS[a.direction][1],
                word,
            )
        else:
            where = f"buying on {a.buy_method} and selling on {a.sell_method}"
            words = (a.buy_method, a.sell_method, word)
        local = a.bucket_start.astimezone(ZoneInfo(inputs.timezone))
        when = "today" if local.date() == inputs.now.astimezone(local.tzinfo).date() else "earlier"
        label = f"{a.severity.value.lower()} anomaly ({what}) {where}, {when}"
        source = [f"anomaly:{stored.id}"]
        facts.add(
            FactTopic.ANOMALY,
            f"Observed value of {label}",
            _fixed(a.value, PRICE_DECIMALS),
            None,
            sources=source,
            keywords=words,
        )
        facts.add(
            FactTopic.ANOMALY,
            f"Usual value (median) before the {label}",
            _fixed(a.baseline_median, PRICE_DECIMALS),
            None,
            sources=source,
            keywords=words,
        )
        facts.add(
            FactTopic.ANOMALY,
            f"Robust score of the {label}",
            _fixed(a.score, SCORE_DECIMALS),
            None,
            sources=source,
            keywords=words,
        )

    return FactSheet(
        generated_at=inputs.now,
        window_start=start,
        window_end=inputs.now,
        provider_id=inputs.provider_id,
        data_mode=inputs.data_mode,
        pair=pair.symbol,
        facts=tuple(facts.items),
    )


class FactSource:
    """Reads the inputs of a fact sheet from storage (blocking; run in a worker thread)."""

    def __init__(
        self,
        *,
        ingestion: IngestionRepository,
        ai: AIRepository,
        provider_id: str,
        data_mode: DataMode,
        pair: TradingPair,
        methods: Sequence[str],
        timezone: str,
    ) -> None:
        self._ingestion = ingestion
        self._ai = ai
        self.provider_id = provider_id
        self.data_mode = data_mode
        self.pair = pair
        self.methods = tuple(methods)
        self.timezone = timezone

    def gather(self, now: datetime, window_hours: int) -> FactInputs:
        since = now - timedelta(hours=window_hours)
        origin = datetime(2000, 1, 1, tzinfo=ZoneInfo(self.timezone))
        return FactInputs(
            now=now,
            window_hours=window_hours,
            provider_id=self.provider_id,
            data_mode=self.data_mode,
            pair=self.pair,
            methods=self.methods,
            timezone=self.timezone,
            hourly=self._ingestion.bucketed_history(
                provider_id=self.provider_id,
                pair=self.pair,
                payment_method_ids=self.methods,
                since=since,
                span=Bucket.HOUR.span,
                origin=origin,
            ),
            latest=self._ai.latest_prices(
                provider_id=self.provider_id, pair=self.pair, payment_method_ids=self.methods
            ),
            opportunities=self._ai.open_opportunities(provider_id=self.provider_id, limit=50),
            anomalies=self._ai.list_anomalies(since=since, limit=200, provider_id=self.provider_id),
            alerts_opened=self._ingestion.alerts_opened_since(self.provider_id, since),
        )
