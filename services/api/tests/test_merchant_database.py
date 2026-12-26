"""Phase 09 storage against an isolated PostgreSQL test database (_test).

Skipped without TEST_DATABASE_URL. The database itself enforces the audit rules: the kill switch
starts ON, actions follow the frozen state machine, proposals are immutable, events are
append-only, one reprice per ad and one reprice in flight at a time, and TOTP steps only increase.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.database.models import MarketSnapshot
from app.database.session import Database
from app.domain import totp
from app.domain.merchant_actions import ActionKind, ActionState
from app.services.merchant.mfa import seal
from app.services.merchant.repository import MerchantRepository
from app.services.merchant.store import (
    LockedError,
    MerchantStoreError,
    NewAction,
    ReplayError,
    StaleStateError,
    StoredAction,
)
from app.services.merchant.workflow import MerchantWorkflow
from tests.merchant_helpers import (
    ADV_NO,
    OPERATOR,
    PASSPHRASE,
    T0,
    TEST_KDF_N,
    Clock,
    FakeBinance,
    config,
    reference,
)
from tests.test_database import migrated, test_database_url  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.database


@pytest.fixture
def db(migrated: Database) -> Iterator[Database]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(
                text(
                    "TRUNCATE merchant_events, merchant_actions, merchant_operators, "
                    "advertisement_snapshots, market_snapshots RESTART IDENTITY CASCADE"
                )
            )
            session.execute(
                text(
                    "UPDATE merchant_controls SET kill_switch = true, changed_by = 'test', "
                    "reason = 'reset' WHERE id = 1"
                )
            )

    clean()
    yield migrated
    clean()


def new_action(adv_no: str = ADV_NO, kind: ActionKind = ActionKind.REPRICE) -> NewAction:
    return NewAction(
        kind=kind,
        adv_no=adv_no,
        side="SELL",
        asset="USDT",
        fiat="UGX",
        payment_method_id="MTNMobileMoney",
        publish_after=kind is ActionKind.REPRICE,
        original_status="ONLINE",
        current_price=Decimal("3700.00"),
        new_price=Decimal("3710.00") if kind is ActionKind.REPRICE else None,
        reference=None if kind is ActionKind.GO_OFFLINE else reference(),
        guardrails={"passed": True},
        ad_read={"advNo": adv_no, "price": "3700.00"},
        ad_fingerprint="0" * 64,
        request_body={"advNo": adv_no, "price": Decimal("3710.00")}
        if kind is ActionKind.REPRICE
        else None,
        body_sha256="1" * 64 if kind is ActionKind.REPRICE else None,
        dry_run=True,
        proposed_by=OPERATOR,
        proposed_at=T0,
        expires_at=T0 + timedelta(minutes=2),
    )


def enroll(repo: MerchantRepository, secret: bytes | None = None) -> int:
    sealed = seal(secret or totp.generate_secret(), PASSPHRASE, n=TEST_KDF_N)
    return repo.enroll_operator(name=OPERATOR, sealed=sealed, at=T0, replace=False).id


def sql(db: Database, statement: str, **params: object) -> None:
    with db.transaction() as session:
        session.execute(text(statement), params)


def confirmed(repo: MerchantRepository, action: StoredAction, op: int, step: int) -> StoredAction:
    return repo.confirm_action(action.id, operator_id=op, step=step, by=OPERATOR, at=T0)


# --- controls ------------------------------------------------------------------------------------


def test_the_kill_switch_row_cannot_be_deleted(db: Database) -> None:
    repo = MerchantRepository(db)
    assert repo.kill_switch_on() is True
    repo.set_kill_switch(on=False, by=OPERATOR, reason="test", at=T0)
    assert repo.kill_switch_on() is False
    with pytest.raises(DBAPIError):
        sql(db, "DELETE FROM merchant_controls")
    repo.set_kill_switch(on=True, by=OPERATOR, reason="test", at=T0)
    assert repo.kill_switch_on() is True


def test_the_kill_switch_reads_on_when_the_database_fails() -> None:
    broken = Database(
        "postgresql://nobody:nothing@127.0.0.1:1/none_test", connect_timeout_seconds=1
    )
    try:
        assert MerchantRepository(broken).kill_switch_on() is True
        with pytest.raises(MerchantStoreError):
            MerchantRepository(broken).list_actions(5)
    finally:
        broken.dispose()


# --- operator -------------------------------------------------------------------------------------


def test_one_active_operator_and_steps_only_increase(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    with pytest.raises(MerchantStoreError, match="already enrolled"):
        enroll(repo)
    repo.consume_step(op, 100, at=T0, purpose="test")
    with pytest.raises(ReplayError):
        repo.consume_step(op, 100, at=T0, purpose="test")
    with pytest.raises(ReplayError):
        repo.consume_step(op, 99, at=T0, purpose="test")
    # The trigger refuses the same even without the repository.
    with pytest.raises(DBAPIError):
        sql(db, "UPDATE merchant_operators SET last_totp_step = 50")
    with pytest.raises(DBAPIError):
        sql(db, "UPDATE merchant_operators SET name = 'someone else'")
    with pytest.raises(DBAPIError):
        sql(db, "DELETE FROM merchant_operators")


def test_rotation_revokes_the_old_operator(db: Database) -> None:
    repo = MerchantRepository(db)
    first = enroll(repo)
    sealed = seal(totp.generate_secret(), PASSPHRASE, n=TEST_KDF_N)
    second = repo.enroll_operator(name=OPERATOR, sealed=sealed, at=T0, replace=True)
    assert second.id != first
    active = repo.active_operator()
    assert active is not None
    assert active.id == second.id
    with pytest.raises(MerchantStoreError):
        repo.consume_step(first, 1, at=T0, purpose="test")


def test_a_check_violation_is_not_reported_as_a_conflict(db: Database) -> None:
    from dataclasses import replace

    repo = MerchantRepository(db)
    broken = replace(new_action(), reference=None)  # a reprice must carry its reference
    with pytest.raises(MerchantStoreError) as caught:
        repo.insert_action(broken)
    assert not isinstance(caught.value, StaleStateError)


def test_a_weak_kdf_is_refused_by_the_database(db: Database) -> None:
    repo = MerchantRepository(db)
    with pytest.raises(MerchantStoreError):
        repo.enroll_operator(
            name=OPERATOR,
            sealed=seal(totp.generate_secret(), PASSPHRASE, n=2**10),
            at=T0,
            replace=False,
        )


def test_auth_failures_are_counted_on_the_locked_row_and_lock(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    # Two "processes" that read the operator before failing still both count.
    for second in range(4):
        repo.record_auth_failure(op, T0 + timedelta(seconds=second))
    state = repo.record_auth_failure(op, T0 + timedelta(seconds=4))
    assert state.failed_attempts == 5
    assert state.locked_until == T0 + timedelta(seconds=4, minutes=15)
    active = repo.active_operator()
    assert active is not None
    assert active.failures == state
    # A lockout set by another process refuses a code that was checked before it.
    with pytest.raises(LockedError):
        repo.consume_step(op, 100, at=T0 + timedelta(seconds=5), purpose="test")
    later = T0 + timedelta(minutes=20)
    repo.consume_step(op, 100, at=later, purpose="test")
    active = repo.active_operator()
    assert active is not None
    assert active.failures.failed_attempts == 0


def test_an_accepted_step_cannot_be_cleared(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    repo.consume_step(op, 100, at=T0, purpose="test")
    with pytest.raises(DBAPIError):
        sql(db, "UPDATE merchant_operators SET last_totp_step = NULL")
    with pytest.raises(ReplayError):
        repo.consume_step(op, 100, at=T0, purpose="test")


def test_the_migration_inserts_the_kill_switch_on(test_database_url: str) -> None:  # noqa: F811
    from alembic import command

    from tests.test_database import alembic_config

    config = alembic_config(test_database_url)
    command.downgrade(config, "0008_ai_intelligence")
    command.upgrade(config, "head")
    fresh = Database(test_database_url, connect_timeout_seconds=5)
    try:
        with fresh.transaction() as session:
            value = session.execute(
                text("SELECT kill_switch FROM merchant_controls WHERE id = 1")
            ).scalar_one()
        assert value is True
    finally:
        fresh.dispose()


# --- actions --------------------------------------------------------------------------------------


def test_one_open_reprice_per_ad(db: Database) -> None:
    repo = MerchantRepository(db)
    repo.insert_action(new_action())
    with pytest.raises(StaleStateError):
        repo.insert_action(new_action())
    repo.insert_action(new_action("99887766554433"))  # another ad is fine
    # Emergency offline is exempt: containment is never blocked by an open reprice.
    repo.insert_action(new_action(kind=ActionKind.GO_OFFLINE))


def test_one_reprice_in_flight_at_a_time(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    a = repo.insert_action(new_action())
    b = repo.insert_action(new_action("99887766554433"))
    confirmed(repo, a, op, 10)
    with pytest.raises(StaleStateError, match="already executing"):
        confirmed(repo, b, op, 11)
    # The step was not consumed by the refused confirm (one transaction), so 11 still works later.
    repo.transition(
        a.id,
        expected=ActionState.CONFIRMED,
        target=ActionState.ABORTED,
        at=T0,
        actor=OPERATOR,
        detail={},
    )
    assert confirmed(repo, b, op, 11).state is ActionState.CONFIRMED


def test_confirm_is_single_use(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    action = repo.insert_action(new_action())
    confirmed(repo, action, op, 10)
    with pytest.raises((StaleStateError, ReplayError)):
        confirmed(repo, action, op, 11)
    other = repo.insert_action(new_action(kind=ActionKind.GO_OFFLINE))
    with pytest.raises(ReplayError):
        confirmed(repo, other, op, 10)  # a used code cannot confirm another action


def test_transitions_check_the_expected_state(db: Database) -> None:
    repo = MerchantRepository(db)
    action = repo.insert_action(new_action())
    with pytest.raises(StaleStateError):
        repo.transition(
            action.id,
            expected=ActionState.CONFIRMED,
            target=ActionState.ABORTED,
            at=T0,
            actor=OPERATOR,
            detail={},
        )
    done = repo.transition(
        action.id,
        expected=ActionState.PROPOSED,
        target=ActionState.CANCELLED,
        at=T0,
        actor=OPERATOR,
        detail={},
    )
    assert done.state is ActionState.CANCELLED
    assert done.finished_at == T0


@pytest.mark.parametrize(
    ("state", "column", "value"),
    [
        ("PUBLISHED", "state", "'PUBLISHED'"),  # PROPOSED -> PUBLISHED is not a transition
        ("PROPOSED", "new_price", "9999"),
        ("PROPOSED", "request_body", "'{}'::jsonb"),
        ("PROPOSED", "body_sha256", "repeat('2', 64)"),
        ("PROPOSED", "adv_no", "'1'"),
        ("PROPOSED", "dry_run", "false"),
    ],
)
def test_the_trigger_refuses_illegal_changes(
    db: Database, state: str, column: str, value: str
) -> None:
    del state
    repo = MerchantRepository(db)
    action = repo.insert_action(new_action())
    statement = f"UPDATE merchant_actions SET {column} = {value} WHERE id = :id"  # noqa: S608
    with pytest.raises(DBAPIError):
        sql(db, statement, id=action.id)
    stored = repo.get_action(action.public_id)
    assert stored == action


def test_terminal_states_are_final_and_rows_are_never_deleted(db: Database) -> None:
    repo = MerchantRepository(db)
    action = repo.insert_action(new_action())
    repo.transition(
        action.id,
        expected=ActionState.PROPOSED,
        target=ActionState.CANCELLED,
        at=T0,
        actor=OPERATOR,
        detail={},
    )
    with pytest.raises(DBAPIError):
        sql(db, "UPDATE merchant_actions SET state = 'PROPOSED' WHERE id = :id", id=action.id)
    with pytest.raises(DBAPIError):
        sql(db, "DELETE FROM merchant_actions WHERE id = :id", id=action.id)


def test_events_are_append_only(db: Database) -> None:
    repo = MerchantRepository(db)
    action = repo.insert_action(new_action())
    events = repo.events(action.id)
    assert [e.event for e in events] == ["PROPOSED"]
    assert events[0].detail["new_price"] == "3710.00"  # Decimal stored exactly, as text
    with pytest.raises(DBAPIError):
        sql(db, "UPDATE merchant_events SET actor = 'x'")
    with pytest.raises(DBAPIError):
        sql(db, "DELETE FROM merchant_events")


def test_the_daily_cap_counts_sent_reprices(db: Database) -> None:
    repo = MerchantRepository(db)
    op = enroll(repo)
    action = confirmed(repo, repo.insert_action(new_action()), op, 10)
    assert repo.reprices_sent_since(T0 - timedelta(days=1)) == 0
    repo.transition(
        action.id,
        expected=ActionState.CONFIRMED,
        target=ActionState.REPRICING,
        at=T0,
        actor=OPERATOR,
        detail={},
        reprice_sent=True,
    )
    assert repo.reprices_sent_since(T0 - timedelta(days=1)) == 1
    assert repo.last_reprice_sent(ADV_NO) == T0


# --- the whole workflow over Postgres -------------------------------------------------------------


def seed_reference(db: Database, at_seconds_before: int = 5, price: str = "3700.00") -> None:
    with db.transaction() as session:
        session.add(
            MarketSnapshot(
                provider_id="binance",
                asset_code="USDT",
                fiat_code="UGX",
                direction="USER_BUYS_ASSET",
                payment_method_id="MTNMobileMoney",
                data_mode="LIVE",
                status="OK",
                observed_at=T0 - timedelta(seconds=at_seconds_before),
                latency_ms=400,
                ad_count=10,
                truncated_by_provider=False,
                best_price=Decimal(price),
                worst_price=Decimal(price),
                total_available_quantity=Decimal("1000"),
                merchant_ad_count=8,
            )
        )


def workflow(db: Database, fake: FakeBinance, clock: Clock, **cfg: object) -> MerchantWorkflow:
    async def no_sleep(_: float) -> None:
        return None

    return MerchantWorkflow(
        store=MerchantRepository(db), ads=fake, config=config(**cfg), clock=clock, sleep=no_sleep
    )


@pytest.mark.anyio
async def test_a_reprice_runs_end_to_end_over_postgres(db: Database) -> None:
    from app.services.merchant.workflow import Credentials

    repo = MerchantRepository(db)
    secret = totp.generate_secret()
    enroll(repo, secret)
    repo.set_kill_switch(on=False, by=OPERATOR, reason="test", at=T0)
    seed_reference(db)
    fake = FakeBinance()
    clock = Clock()
    flow = workflow(db, fake, clock)

    action = await flow.propose_reprice(
        adv_no=ADV_NO, price="3710.00", payment_method_id="MTNMobileMoney", by=OPERATOR
    )
    done = await flow.confirm_and_execute(
        action.public_id,
        by=OPERATOR,
        creds=Credentials(PASSPHRASE, totp.totp(secret, clock()), "3710.00"),
    )
    assert done.state is ActionState.PUBLISHED, (done.outcome_code, done.outcome_detail)
    assert fake.online_prices() <= {"3700.00", "3710.00"}
    trail = [e.event for e in repo.events(done.id)]
    assert trail[0] == "PROPOSED"
    assert trail[-1] == "PUBLISHED"
    assert "CONFIRMED" in trail
    assert repo.reprices_sent_since(T0 - timedelta(days=1)) == 1


@pytest.mark.anyio
async def test_a_dry_run_sends_nothing_over_postgres(db: Database) -> None:
    from app.services.merchant.workflow import Credentials

    repo = MerchantRepository(db)
    secret = totp.generate_secret()
    enroll(repo, secret)
    repo.set_kill_switch(on=False, by=OPERATOR, reason="test", at=T0)
    seed_reference(db)
    fake = FakeBinance()
    clock = Clock()
    flow = workflow(db, fake, clock, dry_run=True)
    action = await flow.propose_reprice(
        adv_no=ADV_NO, price="3710.00", payment_method_id="MTNMobileMoney", by=OPERATOR
    )
    done = await flow.confirm_and_execute(
        action.public_id,
        by=OPERATOR,
        creds=Credentials(PASSPHRASE, totp.totp(secret, clock()), "3710.00"),
    )
    assert done.state is ActionState.DRY_RUN_DONE, (done.outcome_code, done.outcome_detail)
    assert fake.write_labels() == []
    assert repo.reprices_sent_since(T0 - timedelta(days=1)) == 0


@pytest.mark.anyio
async def test_a_stale_reference_refuses_the_proposal_over_postgres(db: Database) -> None:
    from app.services.merchant.workflow import MerchantActionError

    repo = MerchantRepository(db)
    enroll(repo)
    repo.set_kill_switch(on=False, by=OPERATOR, reason="test", at=T0)
    seed_reference(db, at_seconds_before=600)
    flow = workflow(db, FakeBinance(), Clock())
    with pytest.raises(MerchantActionError, match="STALE"):
        await flow.propose_reprice(
            adv_no=ADV_NO, price="3710.00", payment_method_id="MTNMobileMoney", by=OPERATOR
        )
    assert repo.list_actions(5) == []


@pytest.mark.anyio
async def test_the_kill_switch_blocks_proposals_over_postgres(db: Database) -> None:
    from app.services.merchant.workflow import MerchantActionError

    repo = MerchantRepository(db)
    enroll(repo)
    seed_reference(db)
    flow = workflow(db, FakeBinance(), Clock())
    with pytest.raises(MerchantActionError, match="kill switch"):
        await flow.propose_reprice(
            adv_no=ADV_NO, price="3710.00", payment_method_id="MTNMobileMoney", by=OPERATOR
        )
    # Emergency offline is still allowed, and keeps the switch on.
    offline = await flow.propose_offline(adv_no=ADV_NO, by=OPERATOR)
    assert offline.kind is ActionKind.GO_OFFLINE
    assert repo.kill_switch_on() is True
