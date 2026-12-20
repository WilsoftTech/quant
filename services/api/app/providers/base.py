"""The market-data provider contract.

A provider is a *read-only* source of P2P market data. The contract intentionally contains no
methods that place orders, move funds or change advertisements; adding such a capability
requires a new, separately reviewed interface (see docs/decisions/0002).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from app.domain.market import (
    AdvertisementPage,
    AdvertisementQuery,
    MarketAvailability,
    PaymentMethod,
    TradingPair,
)
from app.domain.provider import (
    Capability,
    CapabilityStatus,
    DataMode,
    ProviderCapability,
    ProviderHealth,
)
from app.providers.errors import CapabilityNotSupportedError


class MarketDataProvider(ABC):
    """Base class every market-data provider implements."""

    provider_id: ClassVar[str]
    display_name: ClassVar[str]
    data_mode: ClassVar[DataMode]

    @classmethod
    @abstractmethod
    def capabilities(cls) -> tuple[ProviderCapability, ...]:
        """Static description of what the provider can do and how it was verified."""

    @abstractmethod
    def supported_pairs(self) -> tuple[TradingPair, ...]:
        """Pairs this provider is configured to serve."""

    @abstractmethod
    async def list_payment_methods(self, pair: TradingPair) -> tuple[PaymentMethod, ...]:
        """Payment methods available for the pair's fiat currency."""

    @abstractmethod
    async def get_advertisements(self, query: AdvertisementQuery) -> AdvertisementPage:
        """Advertisements matching the query, best price first for the user's direction."""

    @abstractmethod
    async def market_availability(self, pair: TradingPair) -> MarketAvailability:
        """Whether the pair is currently served, with payment methods and freshness."""

    @abstractmethod
    async def check_health(self) -> ProviderHealth:
        """Probe the provider. Must not raise: failures are reported in the result."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources."""

    # ------------------------------------------------------------------------------------
    def capability(self, capability: Capability) -> ProviderCapability | None:
        return next((c for c in self.capabilities() if c.capability is capability), None)

    def require_capability(self, capability: Capability) -> None:
        cap = self.capability(capability)
        if (
            cap is None
            or not cap.implemented
            or cap.status
            not in {
                CapabilityStatus.VERIFIED_LIVE,
                CapabilityStatus.SIMULATED,
            }
        ):
            raise CapabilityNotSupportedError(
                self.provider_id, f"capability {capability} unavailable"
            )
