"""Load the operator's cost profile from a TOML file (docs/decisions/0009).

The file is operator data: it states real fees and tariffs, with their source and date. It is
never committed (``*.local.toml`` is git-ignored); ``cost_profiles/example.toml`` documents the
format with fictitious values. Loading fails closed: an unreadable or invalid file, or a profile
for another pair, stops the application instead of silently running without costs.

Numbers are parsed as ``Decimal`` (``tomllib`` ``parse_float=Decimal``), so ``0.01`` and
``"0.01"`` are both exact. The string ``"UNKNOWN"`` (or leaving a cost out) marks a cost as
unknown.
"""

from __future__ import annotations

import hashlib
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.domain.costs import CostProfile, parse_unknown
from app.domain.market import TradingPair


class CostProfileError(ValueError):
    """The cost profile file is missing, unreadable or invalid."""


def _unknown_to_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _unknown_to_none(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unknown_to_none(item) for item in value]
    return parse_unknown(value)


def parse_cost_profile(content: bytes) -> CostProfile:
    """Parse and validate TOML ``content``; records its SHA-256."""

    try:
        raw = tomllib.loads(content.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CostProfileError(f"cost profile is not valid UTF-8 TOML: {exc}") from exc
    data = _unknown_to_none(raw)
    data["content_sha256"] = hashlib.sha256(content).hexdigest()
    # TOML arrays of tables arrive as lists; the model stores tuples.
    if isinstance(data.get("transfers"), list):
        data["transfers"] = tuple(data["transfers"])
    try:
        return CostProfile.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise CostProfileError(f"invalid cost profile: {problems}") from exc


def load_cost_profile(path: str | Path, pair: TradingPair) -> CostProfile:
    """Read, validate and check a profile file against the configured trading pair."""

    file = Path(path)
    try:
        content = file.read_bytes()
    except OSError as exc:
        raise CostProfileError(f"cannot read cost profile {file.name!r}: {exc.strerror}") from exc
    profile = parse_cost_profile(content)
    if (profile.asset, profile.fiat) != (pair.asset, pair.fiat):
        raise CostProfileError(
            f"cost profile is for {profile.asset}/{profile.fiat}, "
            f"but the configured pair is {pair.symbol}"
        )
    return profile
