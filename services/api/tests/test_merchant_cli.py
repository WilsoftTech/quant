"""The operator CLI (scripts/merchant.py): refuses when off, and cannot build a writing client."""

from __future__ import annotations

import argparse
import os
from typing import Any

import pytest

from app.services.merchant.workflow import MerchantActionError
from scripts import merchant as cli
from tests.conftest import make_settings

pytestmark = pytest.mark.anyio

LIVE: dict[str, Any] = {
    "market_data_provider": "binance",
    "binance_enabled": True,
    "mock_data_enabled": False,
    "app_env": "development",
    "database_url": "postgresql://user:pw@localhost:5432/wilsoft_test",
    "binance_merchant_api_key": "mock-merchant-key",
    "binance_merchant_api_secret": "mock-merchant-secret",
    "merchant_actions_enabled": True,
}


def parse(*argv: str) -> argparse.Namespace:
    return cli.build_parser().parse_args(list(argv))


def test_the_parser_knows_every_command() -> None:
    assert parse("kill-switch", "status").command == "kill-switch"
    rep = parse(
        "propose", "reprice", "123", "--price", "3710.00", "--payment-method", "MTN", "--by", "Op"
    )
    assert rep.price == "3710.00"  # kept as text: parsed to Decimal by the workflow, never float
    assert parse("propose", "offline", "123", "--by", "Op").action == "offline"
    assert parse("confirm", "abc", "--by", "Op").id == "abc"
    assert parse("recover", "abc", "--note", "checked in the app", "--by", "Op").note
    assert parse("actions").limit == 20


@pytest.mark.parametrize(
    "argv",
    [
        ("confirm", "abc"),  # --by is required
        ("propose", "reprice", "123", "--by", "Op"),  # --price is required
        ("resolve", "abc", "--by", "Op"),  # --note is required
        ("withdraw",),
        ("transfer",),
        ("order", "release"),
        ("ads", "post"),
    ],
)
def test_unknown_or_incomplete_commands_are_refused(argv: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit):
        parse(*argv)


def test_the_cli_refuses_when_merchant_actions_are_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_database(*_: object, **__: object) -> None:
        raise AssertionError("the database must not be opened")

    monkeypatch.setattr(cli, "Database", no_database)
    monkeypatch.setattr(cli, "running_as_root", lambda: False)  # whatever UID runs the suite
    code = cli.run(parse("kill-switch", "status"), make_settings())
    assert code == 2
    assert "MERCHANT_ACTIONS_ENABLED is false" in capsys.readouterr().err


def test_the_cli_refuses_to_run_as_root(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    code = cli.run(parse("kill-switch", "status"), make_settings(**LIVE))
    assert code == 2
    assert "never runs as root" in capsys.readouterr().err


async def test_the_default_client_is_dry_run_and_cannot_write() -> None:
    ads = cli.build_ads(make_settings(**LIVE))
    try:
        assert ads.sends_writes is False
    finally:
        await ads.aclose()


async def test_even_an_acknowledged_live_configuration_cannot_write_while_gates_are_open() -> None:
    settings = make_settings(
        **LIVE,
        merchant_dry_run=False,
        merchant_live_send_acknowledged=True,
        merchant_status_online_code=1,
        merchant_status_offline_code=3,
    )
    ads = cli.build_ads(settings)
    try:
        assert ads.sends_writes is False
    finally:
        await ads.aclose()


def test_build_ads_needs_the_merchant_key() -> None:
    with pytest.raises(MerchantActionError):
        cli.build_ads(make_settings())


def test_only_outcomes_with_a_known_ad_state_count_as_clean() -> None:
    from app.domain.merchant_actions import NEEDS_RESOLUTION, ActionState

    clean = {ActionState(s) for s in cli.CLEAN_OUTCOMES}
    assert clean == {
        ActionState.PUBLISHED,
        ActionState.REPRICED_OFFLINE,
        ActionState.OFFLINE_DONE,
        ActionState.DRY_RUN_DONE,
    }
    assert not clean & NEEDS_RESOLUTION
    assert ActionState.HELD_OFFLINE not in clean
    assert ActionState.REJECTED not in clean
