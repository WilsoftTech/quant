"""API schemas for verified cost profiles (Phase 03A). Decimals serialize as JSON strings."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.costs import (
    Deduction,
    Review,
    SettlementProfile,
    TariffBracket,
    TariffService,
    TariffSource,
    VerificationStatus,
)
from app.domain.market import TradingPair
from app.domain.profitability import Blocker, CostSimulation, P2PRole, SimulatedCharge


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TariffVersionView(_Schema):
    version: int
    status: VerificationStatus = Field(description="Of this version, as of today.")
    content_sha256: str
    created_at: AwareDatetime
    description: str
    amount_currency: str
    fee_currency: str
    deduction: Deduction | None
    tax_inclusive: bool | None
    brackets: list[TariffBracket] = Field(description="Empty: the charge is unknown.")
    zero_evidence: str | None
    published_effective_from: date | None
    published_effective_to: date | None
    source: TariffSource
    open_questions: list[str]
    verification_gaps: list[str] = Field(description="Why this content cannot be verified yet.")
    reviews: list[Review] = Field(description="Append-only, newest first.")


class TariffView(_Schema):
    key: str
    provider: str
    service: TariffService
    payment_method_id: str | None
    usable: bool = Field(description="A verified version applies today.")
    problem: Blocker | None = Field(description="Why no version applies. Null when usable.")
    applied_version: int | None
    latest: TariffVersionView
    versions: int


class TariffDetail(TariffView):
    history: list[TariffVersionView] = Field(description="Every version, newest first.")


class SettlementProfileView(_Schema):
    version: int
    status: VerificationStatus
    content_sha256: str
    created_at: AwareDatetime
    profile: SettlementProfile
    reviews: list[Review]


class RailPairReadiness(_Schema):
    """Whether the costs of one rail pair could support a net figure at all."""

    buy_rail: str
    sell_rail: str
    ready: bool
    blockers: list[Blocker]


class CostProfileOverview(_Schema):
    pair: TradingPair
    checked_on: date
    storage_configured: bool
    tariffs: list[TariffView]
    settlement_profile: SettlementProfileView | None = Field(description="The latest version.")
    profile_problem: Blocker | None
    readiness: list[RailPairReadiness]


class CostSimulationView(_Schema):
    """Costs only. A net figure is never simulated: hypothetical prices cannot pass the gate."""

    pair: TradingPair
    buy_rail: str
    sell_rail: str
    buy_role: P2PRole
    sell_role: P2PRole
    quantity: Decimal
    buy_price: Decimal
    sell_price: Decimal
    fiat_paid: Decimal
    route: CostSimulation
    tariffs: list[SimulatedCharge] = Field(
        description="Every recorded tariff on its own, latest version, whatever its status."
    )
