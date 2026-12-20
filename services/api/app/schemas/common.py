"""Shared response envelope for versioned API endpoints.

Successful ``/api/v1`` responses have the shape ``{"data": ..., "meta": {...}}``. Decimal values
are serialized as JSON strings so no client ever parses money through a binary float.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.logging import request_id_var
from app.domain.provider import DataMode


class ResponseMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str | None
    generated_at: AwareDatetime
    data_mode: DataMode | None = Field(
        default=None,
        description="LIVE or MOCK when the payload contains market data; null otherwise.",
    )


class ApiResponse[T](BaseModel):
    model_config = ConfigDict(extra="forbid")

    data: T
    meta: ResponseMeta


def envelope[T](data: T, data_mode: DataMode | None = None) -> ApiResponse[T]:
    return ApiResponse[T](
        data=data,
        meta=ResponseMeta(
            request_id=request_id_var.get(),
            generated_at=datetime.now(UTC),
            data_mode=data_mode,
        ),
    )
