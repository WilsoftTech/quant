"""Provider-neutral descriptions of capabilities, health and data freshness."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class DataMode(StrEnum):
    """Where data comes from. Never mixed silently."""

    LIVE = "LIVE"
    MOCK = "MOCK"


class FreshnessState(StrEnum):
    LIVE = "LIVE"  # retrieved from a live provider within the freshness window
    STALE = "STALE"  # retrieved from a live provider, but older than the freshness window
    MOCK = "MOCK"  # deterministic simulation data, never real market data
    UNAVAILABLE = "UNAVAILABLE"  # no data could be obtained


class DataFreshness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: FreshnessState
    observed_at: AwareDatetime | None = None
    max_age_seconds: int | None = Field(default=None, ge=0)

    @classmethod
    def live(cls, observed_at: datetime, max_age_seconds: int) -> DataFreshness:
        return cls(
            state=FreshnessState.LIVE, observed_at=observed_at, max_age_seconds=max_age_seconds
        )

    @classmethod
    def mock(cls, observed_at: datetime) -> DataFreshness:
        return cls(state=FreshnessState.MOCK, observed_at=observed_at)

    @classmethod
    def unavailable(cls) -> DataFreshness:
        return cls(state=FreshnessState.UNAVAILABLE)

    def evaluated_at(self, now: datetime | None = None) -> DataFreshness:
        """Re-evaluate LIVE data: past ``max_age_seconds`` it becomes STALE."""

        if self.state is not FreshnessState.LIVE or self.observed_at is None:
            return self
        if self.max_age_seconds is None:
            return self
        current = now or datetime.now(UTC)
        if current - self.observed_at > timedelta(seconds=self.max_age_seconds):
            return self.model_copy(update={"state": FreshnessState.STALE})
        return self


class Capability(StrEnum):
    """Capabilities a market-data provider may offer."""

    PAYMENT_METHODS = "PAYMENT_METHODS"
    PRICE_QUOTE = "PRICE_QUOTE"
    ADVERTISEMENT_SEARCH = "ADVERTISEMENT_SEARCH"
    ADVERTISEMENT_SEARCH_PAGINATED = "ADVERTISEMENT_SEARCH_PAGINATED"
    MERCHANT_STATISTICS = "MERCHANT_STATISTICS"
    MERCHANT_PROFILE = "MERCHANT_PROFILE"
    PERSONAL_TRADE_HISTORY = "PERSONAL_TRADE_HISTORY"
    SUPPORTED_FIAT_LIST = "SUPPORTED_FIAT_LIST"
    ADVERTISEMENT_MANAGEMENT = "ADVERTISEMENT_MANAGEMENT"
    ORDER_PLACEMENT = "ORDER_PLACEMENT"


class CapabilityStatus(StrEnum):
    """Verification status of a capability (see docs/api/BINANCE_P2P_FEASIBILITY.md)."""

    VERIFIED_LIVE = "VERIFIED_LIVE"
    DOCUMENTED_NOT_TESTED = "DOCUMENTED_NOT_TESTED"
    REQUIRES_AUTHENTICATION = "REQUIRES_AUTHENTICATION"
    REQUIRES_MERCHANT_APPROVAL = "REQUIRES_MERCHANT_APPROVAL"
    UNSUPPORTED = "UNSUPPORTED"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"
    SIMULATED = "SIMULATED"  # mock provider only


class ProviderCapability(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    capability: Capability
    status: CapabilityStatus
    implemented: bool = Field(description="Whether this codebase implements the capability.")
    notes: str | None = None
    verified_on: str | None = Field(default=None, description="ISO date of live verification.")


class HealthStatus(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    DISABLED = "DISABLED"
    UNKNOWN = "UNKNOWN"


class ProviderHealth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str
    status: HealthStatus
    data_mode: DataMode
    checked_at: AwareDatetime | None
    latency_ms: int | None = Field(default=None, ge=0)
    error_code: str | None = None
    message: str | None = None
    cached: bool = False
