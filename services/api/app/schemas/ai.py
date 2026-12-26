"""Response models of the AI intelligence endpoints (Phase 08)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.domain.anomaly import AnomalyKind, AnomalySeverity
from app.domain.intelligence import FactTopic
from app.domain.market import TradeDirection
from app.domain.provider import DataMode
from app.services.ai.repository import OutputKind, OutputStatus

AI_LABEL: Final = "AI-generated from stored facts. Not financial advice."


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AIStatusView(_View):
    label: str = AI_LABEL
    enabled: bool
    storage_configured: bool
    provider: Literal["ollama", "openai"]
    model: str | None
    #: True: inference on the operator's own host or network. False: a cloud provider.
    local: bool
    #: Host prompts are sent to when enabled.
    destination: str
    data_sharing: str
    requests_today: int | None
    tokens_today: int | None
    max_requests_per_day: int
    max_tokens_per_day: int
    max_output_tokens: int
    timeout_seconds: float
    window_hours: int
    commentary_interval_hours: int
    last_error: str | None
    anomaly_detection_enabled: bool
    anomaly_threshold: Decimal
    anomaly_baseline_days: int
    last_detected_hour: AwareDatetime | None
    prompt_versions: list[str]


class SourceRef(_View):
    #: As stored: ``kind:id``, e.g. ``snapshot:123`` or ``opportunity:<uuid>``.
    ref: str
    kind: str
    id: str


class FactView(_View):
    id: str
    topic: FactTopic
    label: str
    value: str
    unit: str | None
    sources: list[SourceRef]


class VerificationView(_View):
    status: str
    reasons: list[str]
    invented_numbers: list[str]
    miscited_numbers: list[str]
    unknown_citations: list[str]


class AIOutputView(_View):
    label: str = AI_LABEL
    id: str
    kind: OutputKind
    status: OutputStatus
    created_at: datetime
    provider: str
    model: str
    local: bool
    prompt_version: str
    question: str | None
    #: Shown only when verified (or the "not in the data" answer). Rejected text is withheld.
    text: str | None
    data_mode: DataMode
    window_start: AwareDatetime
    window_end: AwareDatetime
    #: Facts the text cites (all facts in the detail view).
    facts: list[FactView]
    cited_fact_ids: list[str]
    verification: VerificationView | None
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    model_called: bool
    fact_sheet_sha256: str


class AnomalyView(_View):
    id: str
    kind: AnomalyKind
    severity: AnomalySeverity
    series: str
    payment_method_id: str | None
    direction: TradeDirection | None
    buy_method: str | None
    sell_method: str | None
    bucket_start: AwareDatetime
    value: Decimal
    baseline_median: Decimal
    baseline_mad: Decimal
    score: Decimal
    threshold: Decimal
    baseline_points: int
    provider_id: str
    data_mode: DataMode
    pair: str
    detected_at: AwareDatetime
