from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.market import TradingPair
from app.domain.provider import DataMode


class SafetyStatus(BaseModel):
    """Financial-mutation posture. All values are fixed; the platform is read-only."""

    model_config = ConfigDict(extra="forbid")

    read_only: Literal[True] = True
    live_trading_enabled: Literal[False] = False
    withdrawals_enabled: Literal[False] = False
    payment_automation_enabled: Literal[False] = False
    financial_mutation_endpoints: Literal[0] = Field(
        default=0, description="Number of endpoints able to move funds or place orders."
    )


class IntegrationStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Literal["reserved_inactive", "active", "disabled"]
    planned_phase: str


class SystemInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    phase: str
    environment: str
    data_mode: DataMode
    active_provider: str
    timezone: str
    default_pair: TradingPair
    authentication: Literal["not_implemented"] = "not_implemented"
    docs_enabled: bool
    ingestion_enabled: bool
    safety: SafetyStatus
    integrations: list[IntegrationStatus]
