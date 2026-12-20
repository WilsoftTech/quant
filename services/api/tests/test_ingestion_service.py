"""Ingestion service behaviour with a fake clock, fake sleep and an in-memory repository.

Binance traffic is served from recorded fixtures through ``httpx.MockTransport``: these tests
prove scheduling, backoff and storage behaviour, not live availability.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.domain.ingestion import (
    AlertCondition,
    AlertType,
    CycleOutcome,
    SnapshotRecord,
    SnapshotStatus,
    plan_queries,
)
from app.domain.market import TradingPair
from app.domain.provider import DataMode, FreshnessState
from app.providers.base import MarketDataProvider
from app.providers.binance.provider import BinanceP2PProvider
from app.providers.mock import MockMarketDataProvider
from app.services.ingestion.repository import (
    IngestionRepository,
    PurgeResult,
    RetentionPolicy,
    StoredAlert,
)
from app.services.ingestion.service import IngestionConfig, IngestionService
from app.services.ingestion.views import ingestion_status, latest_snapshots
from app.services.provider_registry import ProviderRegistry
from tests.conftest import fixture_bytes

pytestmark = pytest.mark.anyio

PAIR = TradingPair(asset="USDT", fiat="UGX")
START = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
KEY = b"test-pseudonym-key-0123456789abcdef"
METHODS = ("MTNMobileMoney", "airtelmoney", "BANK")


class FakeClock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class FakeSleep:
    clock: FakeClock
    calls: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.clock.advance(seconds)
        await asyncio.sleep(0)


class FakeRepository(IngestionRepository):
    """In-memory stand-in for the database repository."""

    def __init__(self) -> None:
        self.snapshots: list[SnapshotRecord] = []
        self.alerts: list[StoredAlert] = []
        self.purges: list[datetime] = []
        self.fail_inserts = False

    def insert_snapshots(self, records: Sequence[SnapshotRecord]) -> int:
        if self.fail_inserts:
            raise ConnectionError("database down")
        self.snapshots.extend(records)
        return len(records)

    def open_alerts(self, provider_id: str) -> list[StoredAlert]:
        return [a for a in self.alerts if a.resolved_at is None and a.provider_id == provider_id]

    def open_alert(self, provider_id: str, condition: AlertCondition, opened_at: datetime) -> bool:
        if any(a.alert_type is condition.alert_type for a in self.open_alerts(provider_id)):
            return False
        self.alerts.append(
            StoredAlert(
                id=len(self.alerts) + 1,
                provider_id=provider_id,
                alert_type=condition.alert_type,
                severity=condition.severity,
                message=condition.message,
                opened_at=opened_at,
                resolved_at=None,
            )
        )
        return True

    def resolve_alert(self, provider_id: str, alert_type: AlertType, resolved_at: datetime) -> bool:
        for index, alert in enumerate(self.alerts):
            if alert.alert_type is alert_type and alert.resolved_at is None:
                self.alerts[index] = StoredAlert(
                    id=alert.id,
                    provider_id=alert.provider_id,
                    alert_type=alert.alert_type,
                    severity=alert.severity,
                    message=alert.message,
                    opened_at=alert.opened_at,
                    resolved_at=resolved_at,
                )
                return True
        return False

    def purge(self, now: datetime, policy: RetentionPolicy) -> PurgeResult:
        self.purges.append(now)
        return PurgeResult(advertisements=0, market_snapshots=0, health_checks=0, alerts=0)


def config(**overrides: object) -> IngestionConfig:
    values: dict[str, object] = {
        "enabled": True,
        "interval_seconds": 60,
        "payment_method_ids": METHODS,
        "ads_per_query": 20,
        "request_spacing_seconds": 2.0,
        "max_backoff_seconds": 900,
        "flush_interval_seconds": 0,
        "stale_after_seconds": 180,
        "failure_threshold": 3,
        "retention": RetentionPolicy(
            advertisement_days=7, market_summary_days=90, health_check_days=30, alert_days=90
        ),
    }
    values.update(overrides)
    return IngestionConfig(**values)  # type: ignore[arg-type]


def make_service(
    provider: MarketDataProvider,
    *,
    repository: FakeRepository | None = None,
    clock: FakeClock | None = None,
    **config_overrides: object,
) -> tuple[IngestionService, FakeRepository, FakeClock, FakeSleep]:
    clock = clock or FakeClock()
    sleep = FakeSleep(clock)
    repo = repository if repository is not None else FakeRepository()
    registry = ProviderRegistry(
        {provider.provider_id: provider}, provider.provider_id, health_ttl_seconds=60
    )
    service = IngestionService(
        config=config(**config_overrides),
        registry=registry,
        repository=repo,
        queries=plan_queries((PAIR,), METHODS),
        pseudonym_key=KEY,
        clock=clock,
        sleep=sleep,
        random=lambda: 0.5,
    )
    return service, repo, clock, sleep


def binance(
    handler: Callable[[httpx.Request], httpx.Response], clock: FakeClock
) -> BinanceP2PProvider:
    return BinanceP2PProvider(
        pairs=(PAIR,),
        base_url="https://www.binance.com",
        timeout_seconds=2,
        max_age_seconds=60,
        transport=httpx.MockTransport(handler),
        clock=clock,
    )


def fixture_handler(requests: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    """Serve recorded ad lists, re-labelled with the requested payment method."""

    import json

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        side = request.url.params["tradeType"].lower()
        method = request.url.params["tradeMethodIdentifiers"]
        body = json.loads(fixture_bytes(f"binance/ad_list_ugx_{side}.json"))
        for item in body["data"]["items"]:
            item["tradeMethods"] = [method]
        return httpx.Response(200, json=body)

    return handler


# --- successful cycles ----------------------------------------------------------------------


async def test_cycle_polls_every_slice_with_spacing_and_stores_pseudonymized_snapshots() -> None:
    clock = FakeClock()
    requests: list[httpx.Request] = []
    service, repo, _, sleep = make_service(binance(fixture_handler(requests), clock), clock=clock)

    report = await service.run_cycle()

    assert report.outcome is CycleOutcome.SUCCESS
    assert len(requests) == 6
    assert {r.url.params["tradeMethodIdentifiers"] for r in requests} == set(METHODS)
    assert all(r.method == "GET" for r in requests)
    assert sleep.calls == [2.0] * 5  # spacing between requests, none before the first
    assert len(repo.snapshots) == 6
    assert all(s.status is SnapshotStatus.OK for s in repo.snapshots)
    stored = repo.snapshots[0].model_dump_json()
    assert "advertiser_1_01" not in stored  # fixture nicknames never reach storage
    assert service.state.backoff_level == 0
    assert service.state.last_flush_at == clock.now
    assert repo.purges == [clock.now]  # first flush triggers the hourly retention


async def test_latest_view_reports_live_freshness_and_decays_to_stale() -> None:
    clock = FakeClock()
    service, _, _, _ = make_service(binance(fixture_handler([]), clock), clock=clock)
    await service.run_cycle()

    views = latest_snapshots(service)
    assert len(views) == 6
    assert all(v.freshness.state is FreshnessState.LIVE for v in views)
    assert all(v.data_mode is DataMode.LIVE for v in views)
    assert views[0].summary is not None
    assert views[0].summary.best_price is not None

    clock.advance(181)
    assert {v.freshness.state for v in latest_snapshots(service)} == {FreshnessState.STALE}


async def test_mock_ingestion_is_labelled_mock() -> None:
    service, repo, _, _ = make_service(MockMarketDataProvider((PAIR,)))
    await service.run_cycle()
    assert {s.data_mode for s in repo.snapshots} == {DataMode.MOCK}
    assert {v.freshness.state for v in latest_snapshots(service)} == {FreshnessState.MOCK}


# --- failures, backoff and alerts -----------------------------------------------------------


async def test_rate_limit_aborts_the_cycle_and_backs_off() -> None:
    clock = FakeClock()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429)

    service, repo, _, _ = make_service(binance(handler, clock), clock=clock)
    report = await service.run_cycle()

    assert len(requests) == 1  # no further requests once throttled
    assert report.outcome is CycleOutcome.FAILED
    assert report.rate_limited is True
    assert repo.snapshots[0].error_code == "PROVIDER_RATE_LIMITED"
    assert service.state.backoff_level == 1
    assert AlertType.PROVIDER_RATE_LIMITED in service.state.active_alerts
    assert any(a.alert_type is AlertType.PROVIDER_RATE_LIMITED for a in repo.alerts)


async def test_invalid_payload_for_one_slice_does_not_stop_the_cycle() -> None:
    clock = FakeClock()
    calls = {"n": 0}
    good = fixture_handler([])

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, content=b'{"code":"000000","success":true,"data":{}}')
        return good(request)

    service, repo, _, _ = make_service(binance(handler, clock), clock=clock)
    report = await service.run_cycle()

    assert calls["n"] == 6
    assert report.outcome is CycleOutcome.PARTIAL
    assert repo.snapshots[0].error_code == "PROVIDER_INVALID_RESPONSE"
    assert service.state.backoff_level == 0


async def test_unavailable_alert_opens_after_threshold_and_resolves_on_recovery() -> None:
    clock = FakeClock()
    healthy = {"value": False}
    good = fixture_handler([])

    def handler(request: httpx.Request) -> httpx.Response:
        return good(request) if healthy["value"] else httpx.Response(503)

    service, repo, _, _ = make_service(binance(handler, clock), clock=clock)
    for expected_level in (1, 2):
        await service.run_cycle()
        assert service.state.backoff_level == expected_level
        assert AlertType.PROVIDER_UNAVAILABLE not in service.state.active_alerts
    await service.run_cycle()
    assert service.state.consecutive_failed_cycles == 3
    assert AlertType.PROVIDER_UNAVAILABLE in service.state.active_alerts

    # The last good data is never replaced by substitute data: there is none, so UNAVAILABLE.
    assert {v.freshness.state for v in latest_snapshots(service)} == {FreshnessState.UNAVAILABLE}
    assert latest_snapshots(service)[0].last_error_code == "PROVIDER_UNAVAILABLE"

    healthy["value"] = True
    report = await service.run_cycle()
    assert report.outcome is CycleOutcome.SUCCESS
    assert service.state.active_alerts == {}
    assert service.state.backoff_level == 0
    unavailable = [a for a in repo.alerts if a.alert_type is AlertType.PROVIDER_UNAVAILABLE]
    assert len(unavailable) == 1
    assert unavailable[0].resolved_at is not None


async def test_stale_alert_opens_when_data_ages_and_is_restored_after_restart() -> None:
    clock = FakeClock()
    healthy = {"value": True}
    good = fixture_handler([])

    def handler(request: httpx.Request) -> httpx.Response:
        return good(request) if healthy["value"] else httpx.Response(200, content=b"not json")

    service, repo, _, _ = make_service(binance(handler, clock), clock=clock)
    await service.run_cycle()
    healthy["value"] = False
    clock.advance(200)
    await service.run_cycle()
    assert AlertType.DATA_STALE in service.state.active_alerts

    # A new process adopts the open alert from storage instead of opening a duplicate.
    restarted, _, _, _ = make_service(binance(handler, clock), repository=repo, clock=clock)
    await restarted.start()
    try:
        assert AlertType.DATA_STALE in restarted.state.active_alerts
    finally:
        await restarted.stop()
    assert sum(1 for a in repo.alerts if a.alert_type is AlertType.DATA_STALE) == 1


# --- storage --------------------------------------------------------------------------------


async def test_flush_interval_buffers_snapshots_between_writes() -> None:
    service, repo, clock, _ = make_service(
        MockMarketDataProvider((PAIR,)), flush_interval_seconds=900
    )
    await service.run_cycle()  # first flush is always due
    assert len(repo.snapshots) == 6
    clock.advance(60)
    await service.run_cycle()
    assert len(repo.snapshots) == 6
    assert service.buffered_snapshots == 6
    clock.advance(900)
    await service.run_cycle()
    assert len(repo.snapshots) == 18
    assert service.buffered_snapshots == 0


async def test_failed_flush_keeps_snapshots_and_retries() -> None:
    service, repo, _, _ = make_service(MockMarketDataProvider((PAIR,)))
    repo.fail_inserts = True
    await service.run_cycle()
    assert service.buffered_snapshots == 6
    assert service.state.last_flush_failed is True
    assert repo.purges == []  # retention only after a successful flush
    repo.fail_inserts = False
    await service.run_cycle()
    assert len(repo.snapshots) == 12
    assert service.buffered_snapshots == 0


async def test_retention_runs_at_most_hourly() -> None:
    service, repo, clock, _ = make_service(MockMarketDataProvider((PAIR,)))
    await service.run_cycle()
    clock.advance(600)
    await service.run_cycle()
    assert len(repo.purges) == 1
    clock.advance(3600)
    await service.run_cycle()
    assert len(repo.purges) == 2


async def test_status_view() -> None:
    service, _, _, _ = make_service(MockMarketDataProvider((PAIR,)))
    await service.run_cycle()
    status = ingestion_status(service, storage_configured=True)
    assert status.enabled is True
    assert status.queries == 6
    assert status.last_cycle_outcome is CycleOutcome.SUCCESS
    assert status.freshness_counts["MOCK"] == 6
    assert status.last_retention is not None


# --- lifecycle ------------------------------------------------------------------------------


def is_running(service: IngestionService) -> bool:
    return service.state.running


async def test_start_runs_cycles_in_the_background_and_stop_flushes() -> None:
    service, repo, _, _ = make_service(MockMarketDataProvider((PAIR,)), flush_interval_seconds=3600)
    await service.start()
    for _ in range(200):
        if service.state.cycles_completed >= 2:
            break
        await asyncio.sleep(0)
    assert is_running(service)
    assert service.state.cycles_completed >= 2
    assert service.state.next_cycle_at is not None
    await service.stop()
    assert not is_running(service)
    assert service.buffered_snapshots == 0  # the final flush wrote everything
    assert len(repo.snapshots) == 6 * service.state.cycles_completed


async def test_disabled_service_never_starts() -> None:
    service, repo, _, _ = make_service(MockMarketDataProvider((PAIR,)), enabled=False)
    await service.start()
    assert service.state.running is False
    await service.stop()
    assert repo.snapshots == []


def test_enabled_service_requires_storage_and_key() -> None:
    provider = MockMarketDataProvider((PAIR,))
    registry = ProviderRegistry({"mock": provider}, "mock", health_ttl_seconds=60)
    with pytest.raises(ValueError):
        IngestionService(
            config=config(),
            registry=registry,
            repository=None,
            queries=plan_queries((PAIR,), METHODS),
            pseudonym_key=KEY,
        )
