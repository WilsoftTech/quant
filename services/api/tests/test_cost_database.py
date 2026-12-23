"""Verified cost storage, the operator CLI and gate enforcement against PostgreSQL.

Skipped without TEST_DATABASE_URL (a database whose name ends in ``_test``). The tables are
append-only, so tests clean up with TRUNCATE, which the triggers do not cover.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core import config as app_config
from app.database.session import Database
from app.domain.costs import (
    CostProblem,
    Review,
    ReviewDecision,
    SettlementProfile,
    Tariff,
    TariffService,
    content_hash,
)
from app.domain.profitability import BlockerCode
from app.services.costs.repository import CostRepository, CostStoreError
from app.services.opportunities.repository import OpportunityRepository
from scripts import cost_profiles
from tests.conftest import client_for, make_settings
from tests.cost_helpers import (
    MTN,
    MTN_SEND,
    T0,
    TODAY,
    WITHDRAWN,
    bracket,
    review,
    settlement,
    tariff,
    tariffs,
)
from tests.test_database import (  # noqa: F401 - pytest fixtures
    alembic_config,
    migrated,
    test_database_url,
)
from tests.test_ingestion_service import fixture_handler

pytestmark = pytest.mark.database

D = Decimal
#: The advisory-lock key of cost imports, repeated so the test also runs on code without it.
IMPORT_LOCK = 0x57514330
PROFILES = Path(__file__).resolve().parents[1] / "cost_profiles"
SEND = tariff(MTN_SEND, TariffService.WALLET_SEND, bracket(fixed="500", ratio="0.005"))
_CLEAN = (
    "TRUNCATE cost_reviews, tariff_brackets, tariff_versions, settlement_profiles, "
    "cost_profiles, opportunities, market_snapshots CASCADE"
)


@pytest.fixture
def repository(migrated: Database) -> Iterator[CostRepository]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(text(_CLEAN))

    clean()
    yield CostRepository(migrated)
    clean()


def store(repository: CostRepository, item: Tariff | SettlementProfile) -> int:
    add = repository.add_tariff if isinstance(item, Tariff) else repository.add_profile
    return add(item, created_by="Test", now=T0).version  # type: ignore[arg-type]


def verify(repository: CostRepository, item: Tariff | SettlementProfile, version: int = 1) -> None:
    today = datetime.now(UTC)
    decision = review(
        content_hash(item),
        effective_from=TODAY - timedelta(days=30),
        reverify_by=today.date() + timedelta(days=90),
    )
    repository.add_review(item.key, version, decision)


# --- storage ------------------------------------------------------------------------------------


def test_versions_and_reviews_round_trip_exactly(repository: CostRepository) -> None:
    profile = settlement(WITHDRAWN, slippage="0.0015", fixed="250")
    odd = tariff(
        "odd-one", TariffService.WALLET_SEND,
        bracket("0.5", "2500", fixed="0.06", ratio="0.0000000001", minimum="1", maximum="9.99"),
        open_questions=("Why?",), effective_from=TODAY,
    )  # fmt: skip
    for item in (SEND, odd, profile):
        assert store(repository, item) == 1
    book = repository.load(T0)
    assert book.tariffs[MTN_SEND][0].content == SEND
    assert book.tariffs["odd-one"][0].content == odd
    assert book.profiles[0].content == profile
    assert book.tariff(MTN_SEND, TODAY) is CostProblem.PENDING_VERIFICATION  # never pre-approved
    assert book.profile(TODAY) is CostProblem.PENDING_VERIFICATION

    verify(repository, SEND)
    verify(repository, profile)
    book = repository.load(T0)
    assert not isinstance(book.tariff(MTN_SEND, TODAY), CostProblem)
    assert not isinstance(book.profile(TODAY), CostProblem)


def test_reimport_is_idempotent_and_a_change_needs_a_new_review(repository: CostRepository) -> None:
    store(repository, SEND)
    verify(repository, SEND)
    again = repository.add_tariff(SEND, created_by="Test", now=T0)
    assert (again.version, again.created) == (1, False)
    dearer = tariff(MTN_SEND, TariffService.WALLET_SEND, bracket(fixed="900"))
    assert store(repository, dearer) == 2
    assert repository.load(T0).tariff(MTN_SEND, TODAY) is CostProblem.CHANGE_PENDING
    with pytest.raises(CostStoreError, match="not the latest"):
        verify(repository, SEND, 1)
    assert store(repository, SEND) == 3  # going back is also a change


def test_reviews_that_must_be_refused(repository: CostRepository) -> None:
    unknown = tariff("unknown-fee", TariffService.WALLET_SEND)
    store(repository, unknown)
    store(repository, SEND)
    with pytest.raises(CostStoreError, match="unknown"):
        verify(repository, unknown)
    with pytest.raises(CostStoreError, match="different content"):
        repository.add_review(MTN_SEND, 1, review(content_hash(unknown)))
    with pytest.raises(CostStoreError, match="no version 7"):
        verify(repository, SEND, 7)
    with pytest.raises(CostStoreError, match="nothing is stored"):
        repository.add_review("missing-key", 1, review("a" * 64))
    store(repository, settlement())
    with pytest.raises(CostStoreError, match="new version of it"):
        store(repository, settlement(key="someone-else"))
    assert all(not v.reviews for vs in repository.load(T0).tariffs.values() for v in vs)


def test_a_tariff_and_the_profile_cannot_share_a_key(repository: CostRepository) -> None:
    # Lookups try tariffs first: a profile named like a tariff could never be reviewed.
    store(repository, SEND)
    with pytest.raises(CostStoreError, match="already a tariff's key"):
        store(repository, settlement(key=MTN_SEND))
    profile = settlement(key="my-profile")
    store(repository, profile)
    with pytest.raises(CostStoreError, match="already the settlement profile's key"):
        store(repository, tariff("my-profile", TariffService.WALLET_SEND, bracket(fixed="1")))
    book = repository.load(T0)
    assert set(book.tariffs) == {MTN_SEND}
    assert [p.content.key for p in book.profiles] == ["my-profile"]
    verify(repository, profile)  # still reviewable
    assert not isinstance(repository.load(T0).profile(TODAY), CostProblem)


@pytest.mark.parametrize("item", [SEND, settlement(key="my-profile")], ids=["tariff", "profile"])
def test_imports_wait_for_each_other(
    repository: CostRepository,
    migrated: Database,  # noqa: F811
    item: Tariff | SettlementProfile,
) -> None:
    # Both key checks read two tables, so a concurrent import must wait until the other commits.
    done = threading.Event()

    def run() -> None:
        store(repository, item)
        done.set()

    with migrated.transaction() as session:
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IMPORT_LOCK})
        worker = threading.Thread(target=run)
        worker.start()
        assert not done.wait(0.5), "the import did not wait for the lock"
    worker.join(10)
    assert done.is_set()


def test_a_value_the_columns_cannot_hold_is_refused_not_rounded(repository: CostRepository) -> None:
    precise = tariff(MTN_SEND, TariffService.WALLET_SEND, bracket(ratio="0.00000000005"))
    with pytest.raises(ValueError, match="hash"):
        store(repository, precise)
    assert repository.load(T0).tariffs == {}


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE tariff_versions SET provider = 'x'",
        "UPDATE tariff_brackets SET fixed = 0",
        "UPDATE cost_reviews SET decision = 'VERIFIED'",
        "UPDATE settlement_profiles SET capital_ceiling = 1",
        "DELETE FROM cost_reviews",
        "DELETE FROM tariff_brackets",
    ],
)
def test_history_is_append_only(repository: CostRepository, statement: str) -> None:
    store(repository, SEND)
    store(repository, settlement())
    verify(repository, SEND)
    with (
        pytest.raises(DBAPIError, match="append-only"),
        repository._db.transaction() as session,
    ):
        session.execute(text(statement))


def test_a_tampered_row_does_not_load(repository: CostRepository) -> None:
    store(repository, SEND)
    verify(repository, SEND)
    with repository._db.transaction() as session:
        session.execute(text("ALTER TABLE tariff_brackets DISABLE TRIGGER USER"))
        session.execute(text("UPDATE tariff_brackets SET fixed = 0"))
        session.execute(text("ALTER TABLE tariff_brackets ENABLE TRIGGER USER"))
    with pytest.raises(ValueError, match="hash"):
        repository.load(T0)


def test_database_refuses_a_net_figure_without_a_passed_gate(repository: CostRepository) -> None:
    from tests.test_opportunity_database import ID_1, tracked

    opportunities = OpportunityRepository(repository._db)
    opportunities.upsert([tracked()])
    for statement in (
        "UPDATE opportunities SET gate_status = 'BLOCKED'",
        "UPDATE opportunities SET data_mode = 'MOCK'",
        "UPDATE opportunities SET cost_profile_sha256 = NULL",
    ):
        with (
            pytest.raises(IntegrityError, match="net_needs_gate"),
            repository._db.transaction() as session,
        ):
            session.execute(text(statement))
    assert opportunities.get(ID_1) is not None


def test_phase_03_rows_lose_their_self_declared_net_profit(
    repository: CostRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    """Upgrade a row written by Phase 03, whose costs came from the operator's own file."""

    from tests.test_opportunity_database import ID_1, tracked

    db, config = repository._db, alembic_config(test_database_url)
    OpportunityRepository(db).upsert([tracked()])
    old = json.loads(tracked().evaluation.model_dump_json())
    for name in ("gate", "projection"):
        del old[name]
    old |= {"costs": [], "total_costs": "0", "net_profit": "99999", "net_return_ratio": "0.5"}
    old |= {"unknown_costs": []}
    with db.transaction() as session:
        session.execute(
            text("UPDATE opportunities SET details = CAST(:d AS JSONB)"),
            {"d": json.dumps({"evaluation": old})},
        )
    command.downgrade(config, "0003_opportunity_engine")
    with db.transaction() as session:
        assert session.execute(text("SELECT net_profit FROM opportunities")).scalar_one() > 0
    command.upgrade(config, "head")
    with db.transaction() as session:
        row = session.execute(
            text("SELECT net_profit, profitability, gate_status FROM opportunities")
        ).one()
    assert tuple(row) == (None, "GROSS_ONLY", "BLOCKED")
    legacy = OpportunityRepository(db).get(ID_1)
    assert legacy is not None
    assert legacy.evaluation.net_profit is None
    assert "99999" not in legacy.evaluation.model_dump_json()


def test_models_match_the_migrations(
    repository: CostRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    command.check(alembic_config(test_database_url))  # raises on any drift


# --- operator CLI -------------------------------------------------------------------------------


@pytest.fixture
def cli(
    repository: CostRepository,
    test_database_url: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> CostRepository:
    settings = make_settings(database_url=test_database_url)
    monkeypatch.setattr(cost_profiles, "get_settings", lambda: settings)
    return repository


def test_cli_imports_the_repository_tariffs_as_unverified(
    cli: CostRepository, capsys: pytest.CaptureFixture[str]
) -> None:
    pattern = str(PROFILES / "tariffs" / "*.toml")
    assert cost_profiles.run(["import", pattern, "--by", "Tester"]) == 0
    assert cost_profiles.run(["import", str(PROFILES / "example.toml"), "--by", "Tester"]) == 0
    book = cli.load(T0)
    assert len(book.tariffs) == 17
    today = datetime.now(UTC).date()
    assert {book.tariff(key, today) for key in book.tariffs} == {CostProblem.PENDING_VERIFICATION}
    capsys.readouterr()
    assert cost_profiles.run(["list"]) == 0
    output = capsys.readouterr().out
    assert "PENDING_VERIFICATION   mtn-ug-wallet-send v1" in output
    assert "the charge itself is unknown" in output
    assert cost_profiles.run(["import", pattern, "--by", "Tester"]) == 0
    assert "stored" not in capsys.readouterr().out  # nothing changed, nothing written


def _verify(key: str, digest: str, *extra: str) -> list[str]:
    return [
        "verify", key, "--version", "1", "--sha256", digest, "--reviewer", "Tester",
        "--effective-from", TODAY.isoformat(), "--reverify-days", "90", "--note", "checked", *extra,
    ]  # fmt: skip


def test_cli_review_needs_the_hash_that_was_read(
    cli: CostRepository, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    no_hash = SEND.model_copy(update={"source": SEND.source.model_copy(update={"sha256": None})})
    store(cli, no_hash)
    digest = content_hash(no_hash)
    assert cost_profiles.run(["show", MTN_SEND]) == 0
    assert digest in capsys.readouterr().out
    assert cost_profiles.run(_verify(MTN_SEND, "0" * 12)) == 1
    assert cost_profiles.run(_verify(MTN_SEND, digest[:6])) == 1
    assert cost_profiles.run(_verify(MTN_SEND, digest[:12])) == 1  # no evidence attached
    assert "evidence" in capsys.readouterr().err
    page = tmp_path / "page.html"
    page.write_text("<p>Send: 500</p>", encoding="utf-8")
    assert cost_profiles.run(_verify(MTN_SEND, digest[:12], "--evidence-file", str(page))) == 0
    today = datetime.now(UTC).date() + timedelta(days=1)
    stored = cli.load(T0).tariff(MTN_SEND, today)
    assert not isinstance(stored, CostProblem)
    assert stored.reviews[0].evidence_sha256 is not None

    reject = ["reject", MTN_SEND, "--version", "1", "--sha256", digest, "--reviewer", "Tester"]
    assert cost_profiles.run([*reject, "--note", "outdated"]) == 0
    assert cli.load(T0).tariff(MTN_SEND, today) is CostProblem.REJECTED


def test_cli_refuses_bad_input_without_writing(
    cli: CostRepository, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    broken = tmp_path / "broken.toml"
    broken.write_text("nonsense = 1\n", encoding="utf-8")
    good = str(PROFILES / "tariffs" / "mtn_ug.toml")
    assert cost_profiles.run(["import", good, str(broken), "--by", "Tester"]) == 1
    assert cli.load(T0).tariffs == {}  # all files are checked before the first write
    assert cost_profiles.run(["show", "missing-key"]) == 1
    assert "nothing is stored" in capsys.readouterr().err


def test_cli_without_a_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cost_profiles, "get_settings", make_settings)
    assert cost_profiles.run(["list"]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err
    assert app_config.get_settings is not None


# --- the gate in every API, end to end ----------------------------------------------------------


def _live_settings(url: str) -> app_config.Settings:
    return make_settings(
        database_url=url,
        market_data_provider="binance",
        binance_enabled=True,
        mock_data_enabled=False,
        ingestion_enabled=True,
        ingestion_interval_seconds=30,
        ingestion_request_spacing_seconds=0.5,
        advertiser_pseudonym_key="end-to-end-pseudonym-key-0123456789",
    )


def _wait_for_evaluation(client: TestClient) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        engine = client.get("/api/v1/opportunities/engine").json()["data"]
        if engine["evaluations"] >= 1:
            return
        time.sleep(0.2)
    pytest.fail("the engine did not evaluate")


def test_a_net_figure_exists_only_while_every_tariff_is_verified(
    repository: CostRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    """Recorded Binance pages, fictitious verified tariffs. Then one tariff is revoked."""

    items: list[Tariff | SettlementProfile] = [*tariffs(), settlement()]
    for item in items:
        store(repository, item)
        verify(repository, item)
    transport = httpx.MockTransport(fixture_handler([]))
    with client_for(_live_settings(test_database_url), transport) as client:
        _wait_for_evaluation(client)
        engine = client.get("/api/v1/opportunities/engine").json()["data"]
        assert engine["costs"]["ready_rail_pairs"] == 1
        assert engine["costs"]["settlement_profile_version"] == 1

        found = client.get("/api/v1/opportunities").json()["data"]
        net = [o for o in found if o["projection"]]
        assert net, "MTN to MTN has verified costs and a positive recorded spread"
        for item_view in found:
            same_rail = {item_view["buy"]["payment_method_id"]} == {MTN} and {
                item_view["sell"]["payment_method_id"]
            } == {MTN}
            assert (item_view["projection"] is not None) is same_rail
            assert (item_view["gate"]["status"] == "PASSED") is same_rail
            assert item_view["pnl_basis"] == "PROJECTED"
        first = net[0]
        assert first["projection"]["basis"] == "PROJECTED"
        assert D(first["projection"]["net_profit"]) > 0
        used = {t["key"] for t in first["gate"]["tariffs"]}
        assert used == {"p2p-buy", "p2p-sell", "mtn-send", "mtn-receive"}
        overview = client.get("/api/v1/cost-profiles").json()["data"]
        assert [p["ready"] for p in overview["readiness"]].count(True) == 1

        revoked = Review(
            decision=ReviewDecision.REJECTED, reviewer="Tester", reviewed_at=datetime.now(UTC),
            content_sha256=content_hash(SEND), note="The source has changed",
        )  # fmt: skip
        repository.add_review(MTN_SEND, 1, revoked)
        overview = client.get("/api/v1/cost-profiles").json()["data"]
        assert not any(p["ready"] for p in overview["readiness"])
        detail = client.get(f"/api/v1/cost-profiles/tariffs/{MTN_SEND}").json()["data"]
        assert [r["decision"] for r in detail["history"][0]["reviews"]] == ["REJECTED", "VERIFIED"]

        for path in ("/opportunities", "/opportunities?state=all", f"/opportunities/{first['id']}"):
            response = client.get(f"/api/v1{path}")
            assert response.status_code == 200
            assert '"net_profit"' not in response.text, path
        again = client.get(f"/api/v1/opportunities/{first['id']}").json()["data"]
        assert again["profitability"] == "GROSS_ONLY"
        assert [b["code"] for b in again["gate"]["blockers"]] == [BlockerCode.COSTS_CHANGED.value]

    # What was projected then stays in the record, with the exact versions behind it.
    with repository._db.transaction() as session:
        composition = session.execute(text("SELECT composition FROM cost_profiles")).scalar_one()
        kept = session.execute(
            text("SELECT count(*) FROM opportunities WHERE net_profit IS NOT NULL")
        ).scalar_one()
    assert {t["key"]: t["version"] for t in composition["tariffs"]}[MTN_SEND] == 1
    assert kept >= 1


def test_unreadable_tariffs_are_an_error_not_an_empty_list(
    repository: CostRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    store(repository, SEND)
    with repository._db.transaction() as session:
        session.execute(text("ALTER TABLE tariff_brackets DISABLE TRIGGER USER"))
        session.execute(text("UPDATE tariff_brackets SET fixed = 0"))
        session.execute(text("ALTER TABLE tariff_brackets ENABLE TRIGGER USER"))
    with client_for(make_settings(database_url=test_database_url)) as client:
        response = client.get("/api/v1/cost-profiles")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
