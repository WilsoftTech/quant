"""Phase 09 safety guarantees (ADR 0022, AGENTS.md §3): what can change an ad, and what cannot.

Negative tests: forbidden endpoints and actions have no code; no API, scheduler, Telegram, AI or
frontend path reaches the merchant module; real writes are impossible while the live-send gates
are open; the settings refuse every unsafe combination.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from pydantic import ValidationError

from app.core.config import CURRENT_PHASE
from app.main import create_app
from app.providers.binance_merchant import client as merchant_client
from app.providers.binance_merchant.provider import MerchantAds
from tests.conftest import make_settings

SERVICE_DIR = Path(__file__).resolve().parents[1]
APP_DIR = SERVICE_DIR / "app"
SCRIPTS_DIR = SERVICE_DIR / "scripts"
REPO_DIR = SERVICE_DIR.parents[1]
MERCHANT_PROVIDER = APP_DIR / "providers" / "binance_merchant"
MERCHANT_SERVICE = APP_DIR / "services" / "merchant"
MERCHANT_CLI = SCRIPTS_DIR / "merchant.py"


def python_files() -> list[Path]:
    return [*APP_DIR.rglob("*.py"), *SCRIPTS_DIR.rglob("*.py")]


def inside_merchant(path: Path) -> bool:
    return path == MERCHANT_CLI or any(
        folder in path.parents for folder in (MERCHANT_PROVIDER, MERCHANT_SERVICE)
    )


def code_only(path: Path) -> str:
    """The module with docstrings and comments removed, so prose cannot trip a check."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body[0] = ast.Pass()
    return ast.unparse(tree)


def source(folder: Path) -> str:
    return "\n".join(code_only(p) for p in folder.rglob("*.py"))


# --- real writes are impossible now ---------------------------------------------------------------


def test_live_send_gates_are_closed_and_decide_every_write() -> None:
    assert merchant_client.LIVE_SEND_GATES_MET is False
    assert not any(
        merchant_client.writes_allowed(acknowledged=a, dry_run=d)
        for a in (False, True)
        for d in (False, True)
    )
    # The CLI builds its client from writes_allowed only; nothing passes allow_writes=True.
    for path in python_files():
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.keyword) and node.arg == "allow_writes":
                assert not isinstance(node.value, ast.Constant), path
        if "MerchantSignedClient(" in text and path.parent != MERCHANT_PROVIDER:
            assert path == MERCHANT_CLI, path
            assert "allow_writes=writes_allowed(" in text


def test_merchant_actions_are_off_and_dry_run_is_on_by_default() -> None:
    settings = make_settings()
    assert settings.merchant_actions_enabled is False
    assert settings.merchant_dry_run is True
    assert settings.merchant_live_send_acknowledged is False
    assert settings.merchant_status_online_code is None
    assert settings.merchant_key_write_permission is None


# --- the endpoint allow-list ---------------------------------------------------------------------


def test_the_merchant_client_knows_exactly_these_paths() -> None:
    paths = {v for k, v in vars(merchant_client).items() if k.startswith("PATH_")}
    assert paths == {
        "/sapi/v1/account/apiRestrictions",
        "/sapi/v1/c2c/agent/ads/listWithPagination",
        "/sapi/v1/c2c/agent/ads/getDetailByNo",
        "/sapi/v1/c2c/agent/ads/update",
        "/sapi/v1/c2c/agent/ads/updateStatus",
    }
    assert {
        "/sapi/v1/c2c/agent/ads/update",
        "/sapi/v1/c2c/agent/ads/updateStatus",
    } == merchant_client.WRITE_PATHS
    assert set(merchant_client.READ_PATHS) == paths - merchant_client.WRITE_PATHS


def test_the_client_sends_through_two_guarded_methods_only() -> None:
    text = (MERCHANT_PROVIDER / "client.py").read_text(encoding="utf-8")
    assert text.count("await self._client.send(") == 2
    for forbidden in (
        ".post(",
        ".put(",
        ".patch(",
        ".delete(",
        ".request(",
        ".stream(",
        "follow_redirects=True",
    ):
        assert forbidden not in source(MERCHANT_PROVIDER), forbidden


def test_the_provider_has_exactly_three_writes() -> None:
    public = {name for name, _ in inspect.getmembers(MerchantAds) if not name.startswith("_")}
    assert public == {
        "key_permissions",
        "list_ads",
        "ad_detail",
        "aclose",
        "sends_writes",
        "reprice_offline_ad",
        "set_online",
        "set_offline",
    }


FORBIDDEN_ENDPOINTS = (
    "ads/post",
    "complaint/",
    "file-upload",
    "orderMatch/",
    "/capital/",
    "withdraw/apply",
    "/asset/transfer",
    "universalTransfer",
    "/api/v3/order",
    "/sapi/v1/margin",
    "releaseCoin",
    "markOrderAsPaid",
    "cancelOrder",
)


def test_no_code_exists_for_forbidden_endpoints() -> None:
    for path in (
        MERCHANT_PROVIDER / "client.py",
        MERCHANT_PROVIDER / "provider.py",
        *MERCHANT_SERVICE.rglob("*.py"),
        MERCHANT_CLI,
    ):
        text = code_only(path)
        for forbidden in FORBIDDEN_ENDPOINTS:
            assert forbidden not in text, (path.name, forbidden)


def test_the_merchant_code_has_no_trading_or_fund_movement_vocabulary() -> None:
    code = source(MERCHANT_PROVIDER) + source(MERCHANT_SERVICE) + code_only(MERCHANT_CLI)
    for word in (
        "withdraw",
        "transfer",
        "release",
        "escrow",
        "place_order",
        "mark_paid",
        "payment_confirm",
        "ads/post",
        'advStatus": 4',
        "CLOSED",
    ):
        assert word.lower() not in code.lower(), word


def test_ad_status_closed_cannot_be_sent() -> None:
    from app.domain.merchant_actions import AdStatus, StatusCodes

    assert {s.value for s in AdStatus} == {"ONLINE", "OFFLINE", "UNKNOWN"}
    with pytest.raises(ValueError):
        StatusCodes(online=1, offline=3).code(AdStatus.UNKNOWN)


# --- nothing but the operator CLI reaches it ------------------------------------------------------


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_only_the_cli_imports_the_merchant_modules() -> None:
    offenders = []
    for path in python_files():
        if inside_merchant(path):
            continue
        for module in imported_modules(path):
            if module.startswith(("app.providers.binance_merchant", "app.services.merchant")):
                offenders.append(f"{path.relative_to(SERVICE_DIR)} imports {module}")
        text = code_only(path)
        if re.search(r"providers\.binance_merchant|services\.merchant\b|scripts\.merchant\b", text):
            offenders.append(f"{path.relative_to(SERVICE_DIR)} mentions the merchant module")
    assert offenders == []


def test_the_merchant_service_is_not_imported_by_the_api_or_background_code() -> None:
    for folder in (
        "api",
        "services/ingestion",
        "services/notifications",
        "services/ai",
        "services/simulation",
        "providers/ai",
    ):
        for path in (APP_DIR / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "merchant_actions" not in text or folder == "never", path
            assert "binance_merchant" not in text, path
    for name in ("main.py", "services/container.py"):
        text = (APP_DIR / name).read_text(encoding="utf-8")
        assert "merchant" not in text.replace("merchant_score", "").replace("merchants", ""), name


def test_the_merchant_modules_never_import_background_or_inbound_code() -> None:
    for path in (*MERCHANT_PROVIDER.rglob("*.py"), *MERCHANT_SERVICE.rglob("*.py")):
        for module in imported_modules(path):
            assert not module.startswith(
                (
                    "app.api",
                    "app.services.ingestion",
                    "app.services.notifications",
                    "app.services.ai",
                    "app.providers.ai",
                    "fastapi",
                )
            ), (path.name, module)


def test_no_loop_or_scheduler_can_drive_merchant_actions() -> None:
    code = source(MERCHANT_SERVICE) + source(MERCHANT_PROVIDER) + code_only(MERCHANT_CLI)
    for forbidden in (
        "while True",
        "create_task",
        "call_later",
        "schedule",
        "Thread(",
        "add_listener",
        "subscribe",
    ):
        assert forbidden not in code, forbidden


def test_write_methods_are_called_only_by_the_workflow() -> None:
    calls = re.compile(r"\.(reprice_offline_ad|set_online|set_offline|confirm_and_execute)\(")
    callers = {
        str(path.relative_to(SERVICE_DIR))
        for path in python_files()
        if calls.search(path.read_text(encoding="utf-8"))
    }
    assert callers <= {
        str((MERCHANT_SERVICE / "workflow.py").relative_to(SERVICE_DIR)),
        str(MERCHANT_CLI.relative_to(SERVICE_DIR)),
    }
    cli = MERCHANT_CLI.read_text(encoding="utf-8")
    assert not re.search(r"\.(reprice_offline_ad|set_online|set_offline)\(", cli)


def test_the_api_has_no_merchant_route_and_stays_read_only() -> None:
    app = create_app(make_settings())
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert "merchant" not in route.path.lower() or route.path.endswith("/merchants")
            assert "ads" not in route.path.split("/")
            assert (route.methods or set()) <= {"GET", "HEAD"}


def test_the_frontend_has_no_path_to_merchant_writes() -> None:
    web = REPO_DIR / "apps" / "web"
    if not web.exists():  # pragma: no cover - the monorepo always has it
        pytest.skip("apps/web not present")
    files = [
        p
        for p in web.rglob("*")
        if p.suffix in {".ts", ".tsx", ".js", ".mjs"}
        and not {"node_modules", ".next"} & set(p.parts)
    ]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for forbidden in (
            "binance_merchant",
            "/sapi/",
            "ads/update",
            "updateStatus",
            "merchant-actions",
            "merchant_actions",
            "MERCHANT_ACTIONS",
            "MERCHANT_DRY_RUN",
            "reprice",
        ):
            assert forbidden not in text, (str(path.relative_to(web)), forbidden)


# --- settings refuse unsafe combinations ----------------------------------------------------------

DB = "postgresql://user:pw@localhost:5432/wilsoft_test"
LIVE = {
    "market_data_provider": "binance",
    "binance_enabled": True,
    "mock_data_enabled": False,
    "app_env": "development",
    "database_url": DB,
    "binance_merchant_api_key": "mock-merchant-key",
    "binance_merchant_api_secret": "mock-merchant-secret",
}


def test_a_complete_dry_run_configuration_is_accepted() -> None:
    settings = make_settings(merchant_actions_enabled=True, **LIVE)
    assert settings.merchant_dry_run is True


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"binance_merchant_api_key": None}, "BINANCE_MERCHANT_API_KEY"),
        ({"database_url": None}, "DATABASE_URL"),
        ({"market_data_provider": "mock", "mock_data_enabled": True}, "live Binance"),
        ({"app_env": "test"}, "APP_ENV=test"),
        ({"binance_api_key": "mock-merchant-key"}, "different key"),
        ({"merchant_dry_run": False}, "MERCHANT_LIVE_SEND_ACKNOWLEDGED"),
        ({"merchant_dry_run": False, "merchant_live_send_acknowledged": True}, "STATUS"),
        ({"merchant_status_online_code": 1}, "go together"),
        ({"merchant_status_online_code": 1, "merchant_status_offline_code": 1}, "differ"),
        ({"merchant_key_write_permission": "enableWithdrawals"}, "withdrawal"),
        ({"merchant_key_write_permission": "enableInternalTransfer"}, "withdrawal"),
    ],
)
def test_unsafe_merchant_settings_abort_startup(overrides: dict[str, object], message: str) -> None:
    values = {"merchant_actions_enabled": True, **LIVE, **overrides}
    with pytest.raises(ValidationError, match=message):
        make_settings(**values)


def test_dry_run_off_needs_merchant_actions() -> None:
    with pytest.raises(ValidationError, match="MERCHANT_ACTIONS_ENABLED"):
        make_settings(merchant_dry_run=False)


@pytest.mark.parametrize(
    "flag", ["live_trading_enabled", "withdrawals_enabled", "payment_automation_enabled"]
)
def test_trading_withdrawal_and_payment_flags_still_abort(flag: str) -> None:
    with pytest.raises(ValidationError, match="read-only"):
        make_settings(**{flag: True, "merchant_actions_enabled": True, **LIVE})


@pytest.mark.parametrize(
    "bad",
    [
        {"merchant_max_price_deviation_bps": 501},
        {"merchant_max_undercut_bps": 101},
        {"merchant_max_price_step_bps": 301},
        {"merchant_daily_action_cap": 51},
        {"merchant_proposal_validity_seconds": 301},
        {"merchant_min_interval_seconds": 29},
    ],
)
def test_guardrail_settings_have_hard_bounds(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**bad)


def test_merchant_secrets_are_masked() -> None:
    settings = make_settings(merchant_actions_enabled=True, **LIVE)
    assert "mock-merchant-secret" not in repr(settings)
    assert "mock-merchant-key" not in repr(settings)


def test_the_current_phase_is_09() -> None:
    assert CURRENT_PHASE == "PHASE_09"


# --- profitability and books are untouched --------------------------------------------------------


def test_the_merchant_code_never_computes_net_profit_or_writes_the_books() -> None:
    code = source(MERCHANT_SERVICE) + source(MERCHANT_PROVIDER) + code_only(MERCHANT_CLI)
    for forbidden in (
        "NetProjection",
        "ProfitGate",
        "app.domain.profitability",
        "LedgerRepository",
        "JournalEntry",
        "services.ledger",
        "opportunit",
    ):
        assert forbidden not in code, forbidden
