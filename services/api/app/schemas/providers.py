from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.domain.provider import DataMode, ProviderCapability


class ProviderSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    data_mode: DataMode
    enabled: bool
    active: bool
    capabilities: list[ProviderCapability]
