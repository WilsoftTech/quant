"""Strategy and assumption files (TOML) for the operator CLI and the paper runner.

A file holds a ``[strategy]`` table, an ``[assumptions]`` table, or both. Numbers are parsed as
``Decimal``. Importing a strategy stores a new version in the database; assumptions are passed to
each run and recorded with it.
"""

from __future__ import annotations

import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from app.domain.strategy import ExecutionAssumptions, Strategy


class SimulationFileError(ValueError):
    """The file is missing, unreadable or invalid."""


def _tuples(value: Any) -> Any:
    """TOML arrays become tuples, as the frozen models expect."""

    if isinstance(value, dict):
        return {key: _tuples(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


class SimulationFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: Strategy | None = None
    assumptions: ExecutionAssumptions | None = None

    @model_validator(mode="after")
    def _content(self) -> SimulationFile:
        if self.strategy is None and self.assumptions is None:
            raise ValueError("the file contains neither [strategy] nor [assumptions]")
        return self


def parse_simulation_file(content: bytes) -> SimulationFile:
    try:
        raw = tomllib.loads(content.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SimulationFileError(f"not valid UTF-8 TOML: {exc}") from exc
    try:
        return SimulationFile.model_validate(_tuples(raw))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise SimulationFileError(f"invalid file: {problems}") from exc


def load_simulation_file(path: str | Path) -> SimulationFile:
    file = Path(path)
    try:
        content = file.read_bytes()
    except OSError as exc:
        raise SimulationFileError(f"cannot read {file.name!r}: {exc.strerror}") from exc
    return parse_simulation_file(content)


def load_assumptions(path: str | Path | None) -> ExecutionAssumptions:
    """The assumptions in ``path``; the documented conservative defaults without one."""

    if path is None:
        return ExecutionAssumptions.conservative()
    found = load_simulation_file(path).assumptions
    if found is None:
        raise SimulationFileError(f"{Path(path).name!r} has no [assumptions] table")
    return found
