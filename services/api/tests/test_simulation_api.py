"""Phase 06 without a database: API, configuration, files and safety guards."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domain.strategy import ExecutionAssumptions
from app.providers.mock import MockMarketDataProvider
from app.services.simulation.backtest import MOCK_PROVIDER_ID, data_mode_of
from app.services.simulation.files import (
    SimulationFileError,
    load_assumptions,
    load_simulation_file,
    parse_simulation_file,
)
from tests.conftest import client_for, make_settings

APP_DIR = Path(__file__).resolve().parents[1] / "app"
SERVICE_DIR = APP_DIR.parent
SIMULATION_MODULES = (
    APP_DIR / "domain" / "strategy.py",
    APP_DIR / "domain" / "simulation.py",
    APP_DIR / "domain" / "performance.py",
    *sorted((APP_DIR / "services" / "simulation").glob("*.py")),
    SERVICE_DIR / "scripts" / "simulation.py",
)


def test_paper_status_without_a_database(client: TestClient) -> None:
    response = client.get("/api/v1/simulation/paper")
    assert response.status_code == 200
    body = response.json()
    data = body["data"]
    assert data["result_mode"] == "PAPER"
    assert (data["enabled"], data["active"], data["run_id"]) == (False, False, None)
    assert body["meta"]["data_mode"] == "MOCK"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/simulation/strategies",
        "/api/v1/simulation/runs",
        "/api/v1/simulation/runs/00000000-0000-4000-8000-000000000001",
        "/api/v1/simulation/runs/00000000-0000-4000-8000-000000000001/cycles",
    ],
)
def test_stored_simulation_reads_need_the_database(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_run_ids_are_validated(client: TestClient) -> None:
    assert client.get("/api/v1/simulation/runs/not-a-uuid").status_code == 422
    assert client.get("/api/v1/simulation/runs?kind=LIVE").status_code == 422


def test_paper_trading_configuration_fails_closed() -> None:
    with pytest.raises(ValidationError) as caught:
        make_settings(paper_trading_enabled=True)
    message = str(caught.value)
    for needed in ("INGESTION_ENABLED", "DATABASE_URL", "PAPER_STRATEGY_KEY"):
        assert needed in message
    with pytest.raises(ValidationError):
        make_settings(paper_strategy_key="Not A Key")
    blank = make_settings(
        paper_strategy_key=" ", paper_strategy_version="", paper_assumptions_file=""
    )
    assert blank.paper_strategy_key is None
    assert blank.paper_strategy_version is None
    assert blank.paper_assumptions_file is None
    assert blank.simulation_retention_days == 180


def test_paper_runner_disabled_by_default_registers_no_listener() -> None:
    with client_for(make_settings()) as client:
        container = client.app.state.container  # type: ignore[attr-defined]
        assert not container.paper.active
        assert container.paper.on_cycle not in container.ingestion._listeners


def test_example_files_parse() -> None:
    example = load_simulation_file(SERVICE_DIR / "strategies" / "example.toml")
    assert example.strategy is not None
    assert example.strategy.key == "mtn-same-rail-example"
    # The shipped assumptions file states the documented defaults, nothing else.
    assumptions = load_assumptions(SERVICE_DIR / "strategies" / "assumptions.toml")
    assert assumptions == ExecutionAssumptions.conservative()
    assert load_assumptions(None) == ExecutionAssumptions.conservative()


def test_bad_files_are_refused(tmp_path: Path) -> None:
    for content in (b"not toml [", b"[other]\nx = 1\n", b"", b"[assumptions]\nunknown = 1\n"):
        with pytest.raises(SimulationFileError):
            parse_simulation_file(content)
    with pytest.raises(SimulationFileError):
        load_simulation_file(tmp_path / "missing.toml")
    only_strategy = tmp_path / "s.toml"
    only_strategy.write_text(
        (SERVICE_DIR / "strategies" / "example.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(SimulationFileError, match="no \\[assumptions\\]"):
        load_assumptions(only_strategy)


def test_mock_provider_id_matches_the_mock_provider() -> None:
    assert MockMarketDataProvider.provider_id == MOCK_PROVIDER_ID
    assert data_mode_of("mock").value == "MOCK"
    assert data_mode_of("binance").value == "LIVE"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


@pytest.mark.parametrize("path", SIMULATION_MODULES, ids=lambda p: p.name)
def test_simulation_code_has_no_path_to_a_provider_or_the_network(path: Path) -> None:
    """No strategy, replay or paper run can reach a market-data provider or send a request."""

    for module in _imports(path):
        assert not module.startswith("app.providers"), module
        assert module.split(".")[0] not in {"httpx", "requests", "urllib", "socket"}, module


def test_domain_simulation_modules_stay_pure() -> None:
    for name in ("strategy.py", "simulation.py", "performance.py"):
        for module in _imports(APP_DIR / "domain" / name):
            assert not module.startswith(("app.services", "app.database", "sqlalchemy", "anyio"))
