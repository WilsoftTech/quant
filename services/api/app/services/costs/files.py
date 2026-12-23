"""Read tariffs and settlement profiles from TOML files (docs/decisions/0012).

Files are the *input format* for the operator CLI, never a runtime source of costs: importing
one creates an unreviewed version in the database. Numbers are parsed as ``Decimal``.
"""

from __future__ import annotations

import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from app.domain.costs import SettlementProfile, Tariff


class CostFileError(ValueError):
    """The file is missing, unreadable or invalid."""


class CostFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tariffs: tuple[Tariff, ...] = ()
    settlement_profile: SettlementProfile | None = None

    @model_validator(mode="after")
    def _content(self) -> CostFile:
        keys = [t.key for t in self.tariffs]
        if len(set(keys)) != len(keys):
            raise ValueError("contradictory file: a tariff key appears more than once")
        if not keys and self.settlement_profile is None:
            raise ValueError("the file contains neither tariffs nor a settlement profile")
        return self


def _tuples(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _tuples(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


def parse_cost_file(content: bytes) -> CostFile:
    try:
        raw = tomllib.loads(content.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CostFileError(f"not valid UTF-8 TOML: {exc}") from exc
    try:
        return CostFile.model_validate(_tuples(raw))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise CostFileError(f"invalid cost file: {problems}") from exc


def load_cost_file(path: str | Path) -> CostFile:
    file = Path(path)
    try:
        content = file.read_bytes()
    except OSError as exc:
        raise CostFileError(f"cannot read {file.name!r}: {exc.strerror}") from exc
    return parse_cost_file(content)
