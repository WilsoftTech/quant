"""Phase 09 test doubles: an in-memory MerchantStore and a fake Binance merchant account.

``FakeBinance`` keeps one ad and records every state it passes through, so tests can assert the
central guarantee directly: the ad is never online at a price other than its original price or
the exact confirmed price that was read back and re-checked.
"""

from __future__ import annotations

import copy
import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.domain import totp
from app.domain.ledger_sources import KeyPermissions
from app.domain.market import TradeDirection
from app.domain.merchant_actions import (
    IN_FLIGHT,
    OPEN_STATES,
    ActionKind,
    ActionState,
    AdRead,
    MarketReference,
    PriceLimits,
    StatusCodes,
    body_changes,
    canonical_json,
    ensure_transition,
)
from app.providers.binance_merchant.provider import WriteReport, WriteResult, parse_ad
from app.providers.errors import ProviderTimeoutError
from app.services.merchant.mfa import (
    NO_FAILURES,
    FailureState,
    SealedSecret,
    after_failure,
    is_locked,
    seal,
)
from app.services.merchant.store import (
    LockedError,
    MerchantStoreError,
    NewAction,
    OperatorRecord,
    ReplayError,
    StaleStateError,
    StoredAction,
    StoredEvent,
)
from app.services.merchant.workflow import Credentials, MerchantConfig, MerchantWorkflow

T0 = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
CODES = StatusCodes(online=1, offline=3)
PASSPHRASE = "correct horse battery staple"
OPERATOR = "Operator"
TEST_KDF_N = 2**14  # the migration's minimum; production uses 2**17
ADV_NO = "11223344556677"


def ad_raw(**changes: Any) -> dict[str, Any]:
    """A sanitized ad object shaped like the Skill's AgentAdDetailResp (MOCK values)."""

    raw: dict[str, Any] = {
        "advNo": ADV_NO,
        "classify": "mass",
        "tradeType": "SELL",
        "asset": "USDT",
        "fiatUnit": "UGX",
        "advStatus": CODES.online,
        "priceType": 1,
        "priceFloatingRatio": Decimal("0"),
        "price": "3700.00",
        "initAmount": Decimal("500"),
        "surplusAmount": Decimal("420.5"),
        "tradableQuantity": Decimal("420.5"),
        "maxSingleTransAmount": Decimal("2000000"),
        "minSingleTransAmount": Decimal("50000"),
        "payTimeLimit": 15,
        "remarks": "MOCK ad",
        "autoReplyMsg": "",
        "buyerKycLimit": 1,
        "buyerRegDaysLimit": 0,
        "buyerBtcPositionLimit": Decimal("0"),
        "takerAdditionalKycRequired": 0,
        "tradeMethods": [{"identifier": "MTNMobileMoney", "tradeMethodName": "MTN"}],
        "commissionRate": Decimal("0.001"),
        "createTime": 1766700000000,
    }
    raw.update(changes)
    return raw


def reference(price: str = "3700.00", *, age_seconds: int = 5, **changes: Any) -> MarketReference:
    values: dict[str, Any] = {
        "snapshot_id": 1,
        "direction": TradeDirection.USER_BUYS_ASSET,
        "payment_method_id": "MTNMobileMoney",
        "asset": "USDT",
        "fiat": "UGX",
        "best_price": Decimal(price),
        "observed_at": T0 - timedelta(seconds=age_seconds),
        "data_mode": "LIVE",
    }
    values.update(changes)
    return MarketReference(**values)


def config(**changes: Any) -> MerchantConfig:
    base = MerchantConfig(
        status_codes=CODES,
        limits=PriceLimits(
            max_deviation_bps=Decimal(150),
            max_undercut_bps=Decimal(25),
            max_step_bps=Decimal(100),
            max_age=timedelta(seconds=60),
        ),
        daily_cap=10,
        min_interval=timedelta(seconds=60),
        validity=timedelta(seconds=120),
        dry_run=False,
        write_flag="enableC2cAdWrite",
        timezone="Africa/Kampala",
        read_spacing_seconds=0,
    )
    return replace(base, **changes)


class Clock:
    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


# --- fake Binance ------------------------------------------------------------------------


@dataclass
class FakeBinance:
    raw: dict[str, Any] = field(default_factory=ad_raw)
    flags: dict[str, bool] = field(
        default_factory=lambda: {"enableReading": True, "enableC2cAdWrite": True}
    )
    ip_restricted: bool = True
    sends_writes: bool = True
    #: Scripted results by write label ("set_offline", "set_online", "reprice"); popped in order.
    results: dict[str, list[WriteResult]] = field(default_factory=dict)
    #: Whether an UNKNOWN write was in fact applied by Binance.
    unknown_applied: bool = False
    #: Binance stores this price instead of the one sent (rounding, drift).
    stored_price_override: str | None = None
    #: Reads that fail (by read count, 1-based) or all reads after a count.
    failing_reads: set[int] = field(default_factory=set)
    #: Called after each write is applied: (label, raw) → may mutate raw.
    after_write: Callable[[str, dict[str, Any]], None] | None = None
    #: Ignore set_offline (the ad stays online although Binance said OK).
    ignore_offline: bool = False
    #: Key checks that fail (by count, 1-based), and a hook run on each check (count).
    failing_key_checks: set[int] = field(default_factory=set)
    on_key_check: Callable[[int], None] | None = None
    writes: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    timeline: list[tuple[str, int, str]] = field(default_factory=list)
    reads: int = 0
    key_checks: int = 0

    def __post_init__(self) -> None:
        self._mark("initial")

    def _mark(self, event: str) -> None:
        self.timeline.append((event, int(self.raw["advStatus"]), str(self.raw["price"])))

    @property
    def status(self) -> int:
        return int(self.raw["advStatus"])

    @property
    def price(self) -> str:
        return str(self.raw["price"])

    def online_prices(self) -> set[str]:
        return {price for _e, status, price in self.timeline if status == CODES.online}

    async def key_permissions(self) -> KeyPermissions:
        self.key_checks += 1
        if self.on_key_check is not None:
            self.on_key_check(self.key_checks)
        if self.key_checks in self.failing_key_checks:
            raise ProviderTimeoutError("binance", "scripted key-check timeout")
        return KeyPermissions(flags=dict(self.flags), ip_restricted=self.ip_restricted)

    async def list_ads(self) -> list[AdRead]:
        return [parse_ad(copy.deepcopy(self.raw))]

    async def ad_detail(self, adv_no: str) -> AdRead:
        self.reads += 1
        if self.reads in self.failing_reads:
            raise ProviderTimeoutError("binance", "scripted read timeout")
        assert adv_no == self.raw["advNo"]
        return parse_ad(copy.deepcopy(self.raw))

    def _result(self, label: str) -> WriteResult:
        queue = self.results.get(label)
        return queue.pop(0) if queue else WriteResult.OK

    def _apply(self, label: str, change: Callable[[], None], result: WriteResult) -> None:
        if result is WriteResult.OK or (result is WriteResult.UNKNOWN and self.unknown_applied):
            change()
            if self.after_write is not None:
                self.after_write(label, self.raw)
            self._mark(label)

    async def reprice_offline_ad(self, ad: AdRead, body: dict[str, Any]) -> WriteReport:
        assert self.sends_writes, "a write reached Binance in dry run"
        assert body_changes(ad, body) == {"price"}
        assert "advStatus" not in body
        self.writes.append(("reprice", dict(body)))
        result = self._result("reprice")

        def change() -> None:
            self.raw["price"] = self.stored_price_override or str(body["price"])

        self._apply("reprice", change, result)
        return WriteReport(result, 200, "000000")

    async def set_online(self, adv_no: str, codes: StatusCodes) -> WriteReport:
        return await self._status("set_online", codes.online)

    async def set_offline(self, adv_no: str, codes: StatusCodes) -> WriteReport:
        return await self._status("set_offline", codes.offline)

    async def _status(self, label: str, code: int) -> WriteReport:
        assert self.sends_writes, "a write reached Binance in dry run"
        self.writes.append((label, {"advStatus": code}))
        result = self._result(label)

        def change() -> None:
            if not (label == "set_offline" and self.ignore_offline):
                self.raw["advStatus"] = code

        self._apply(label, change, result)
        return WriteReport(result, 200, "000000")

    def write_labels(self) -> list[str]:
        return [label for label, _ in self.writes]


# --- in-memory store -------------------------------------------------------------------------


def widen(value: Any) -> Any:
    """What NUMERIC(38,18) returns: the same number at scale 18 (``3710.00`` -> 3710.000...)."""

    return None if value is None else Decimal(value).quantize(Decimal("1E-18"))


def as_jsonb(value: Any) -> Any:
    """What a JSONB round trip returns: Decimals become their exact strings, like json_safe."""

    return None if value is None else json.loads(canonical_json(value))


@dataclass
class _Row:
    action: StoredAction
    totp_step: int | None = None
    reprice_sent_at: datetime | None = None


class InMemoryStore:
    """Mirrors MerchantRepository and migration 0009's rules, with failure injection."""

    def __init__(self) -> None:
        self.kill = False
        self.operators: list[OperatorRecord] = []
        self.rows: dict[int, _Row] = {}
        self.event_log: list[StoredEvent] = []
        self.references: dict[tuple[str, str], MarketReference] = {}
        self._ids = itertools.count(1)
        self._event_ids = itertools.count(1)
        #: Raise MerchantStoreError when a transition to one of these targets is attempted.
        self.fail_transition_to: set[ActionState] = set()
        self.fail_events = False

    # kill switch
    def kill_switch_on(self) -> bool:
        return self.kill

    def set_kill_switch(self, *, on: bool, by: str, reason: str, at: datetime) -> None:
        self.kill = on
        self._log(None, "KILL_SWITCH_ON" if on else "KILL_SWITCH_OFF", None, by, {}, at)

    # operator
    def active_operator(self) -> OperatorRecord | None:
        return self.operators[-1] if self.operators else None

    def enroll_operator(
        self, *, name: str, sealed: SealedSecret, at: datetime, replace: bool
    ) -> OperatorRecord:
        if self.operators and not replace:
            raise MerchantStoreError("an operator is already enrolled")
        record = OperatorRecord(
            id=len(self.operators) + 1,
            name=name,
            sealed=sealed,
            last_totp_step=None,
            failures=NO_FAILURES,
            enrolled_at=at,
        )
        self.operators.append(record)
        return record

    def _replace_operator(self, record: OperatorRecord) -> None:
        self.operators[-1] = record

    def record_auth_failure(self, operator_id: int, at: datetime) -> FailureState:
        state = after_failure(self.operators[-1].failures, at)
        self._replace_operator(replace(self.operators[-1], failures=state))
        self._log(None, "AUTH_FAILED", None, self.operators[-1].name, {}, at)
        return state

    def _take_step(self, step: int, at: datetime) -> None:
        current = self.operators[-1]
        if is_locked(current.failures, at):
            raise LockedError("too many failed attempts: try again later")
        if current.last_totp_step is not None and step <= current.last_totp_step:
            raise ReplayError("this code was already used")
        self._replace_operator(replace(current, last_totp_step=step, failures=NO_FAILURES))

    def consume_step(self, operator_id: int, step: int, *, at: datetime, purpose: str) -> None:
        self._take_step(step, at)

    # actions
    def insert_action(self, action: NewAction) -> StoredAction:
        if action.kind is ActionKind.REPRICE and any(
            r.action.adv_no == action.adv_no
            and r.action.kind is ActionKind.REPRICE
            and r.action.state in OPEN_STATES
            for r in self.rows.values()
        ):
            raise StaleStateError("another reprice of this ad is already open")
        new_id = next(self._ids)
        ref = action.reference
        stored = StoredAction(
            id=new_id,
            public_id=f"00000000-0000-4000-8000-{new_id:012d}",
            kind=action.kind,
            state=ActionState.PROPOSED,
            adv_no=action.adv_no,
            side=action.side,
            asset=action.asset,
            fiat=action.fiat,
            payment_method_id=action.payment_method_id,
            publish_after=action.publish_after,
            original_status=action.original_status,
            current_price=widen(action.current_price),
            new_price=widen(action.new_price),
            reference_price=None if ref is None else widen(ref.best_price),
            ad_read=as_jsonb(action.ad_read),
            ad_fingerprint=action.ad_fingerprint,
            request_body=as_jsonb(action.request_body),
            body_sha256=action.body_sha256,
            dry_run=action.dry_run,
            proposed_by=action.proposed_by,
            proposed_at=action.proposed_at,
            expires_at=action.expires_at,
            confirmed_by=None,
            confirmed_at=None,
            outcome_code=None,
            outcome_detail=None,
            finished_at=None,
        )
        self.rows[new_id] = _Row(stored)
        self._log(new_id, "PROPOSED", "PROPOSED", action.proposed_by, {}, action.proposed_at)
        return stored

    def get_action(self, public_id: str) -> StoredAction | None:
        return next((r.action for r in self.rows.values() if r.action.public_id == public_id), None)

    def list_actions(self, limit: int) -> list[StoredAction]:
        return [r.action for r in sorted(self.rows.values(), key=lambda r: -r.action.id)][:limit]

    def open_actions(self, adv_no: str) -> list[StoredAction]:
        return [
            r.action
            for r in self.rows.values()
            if r.action.adv_no == adv_no and r.action.state in OPEN_STATES
        ]

    def confirm_action(
        self, action_id: int, *, operator_id: int, step: int, by: str, at: datetime
    ) -> StoredAction:
        row = self.rows[action_id]
        if row.action.state is not ActionState.PROPOSED:
            raise StaleStateError("the action is no longer awaiting confirmation")
        if row.action.kind is ActionKind.REPRICE and any(
            r.action.kind is ActionKind.REPRICE and r.action.state in IN_FLIGHT
            for r in self.rows.values()
        ):
            raise StaleStateError("another action is already executing")
        self._take_step(step, at)
        row.action = replace(
            row.action, state=ActionState.CONFIRMED, confirmed_by=by, confirmed_at=at
        )
        row.totp_step = step
        self._log(action_id, "CONFIRMED", "CONFIRMED", by, {}, at)
        return row.action

    def transition(
        self,
        action_id: int,
        *,
        expected: ActionState,
        target: ActionState,
        at: datetime,
        actor: str,
        detail: dict[str, Any],
        outcome_code: str | None = None,
        outcome_detail: str | None = None,
        reprice_sent: bool = False,
    ) -> StoredAction:
        ensure_transition(expected, target)
        if target in self.fail_transition_to:
            raise MerchantStoreError(f"scripted database failure moving to {target.value}")
        row = self.rows[action_id]
        if row.action.state is not expected:
            raise StaleStateError(f"expected {expected.value}, found {row.action.state.value}")
        row.action = replace(
            row.action,
            state=target,
            outcome_code=outcome_code if outcome_code is not None else row.action.outcome_code,
            outcome_detail=outcome_detail or row.action.outcome_detail,
            finished_at=None if target in IN_FLIGHT else at,
        )
        if reprice_sent:
            row.reprice_sent_at = at
        self._log(action_id, target.value, target.value, actor, dict(detail), at)
        return row.action

    def add_event(
        self,
        action_id: int | None,
        *,
        event: str,
        state: ActionState | None,
        actor: str,
        detail: dict[str, Any],
        at: datetime,
    ) -> None:
        if self.fail_events:
            raise MerchantStoreError("scripted database failure writing an event")
        self._log(action_id, event, None if state is None else state.value, actor, detail, at)

    def _log(
        self,
        action_id: int | None,
        event: str,
        state: str | None,
        actor: str,
        detail: dict[str, Any],
        at: datetime,
    ) -> None:
        self.event_log.append(
            StoredEvent(next(self._event_ids), action_id, at, event, state, actor, detail)
        )

    def events(self, action_id: int) -> list[StoredEvent]:
        return [e for e in self.event_log if e.action_id == action_id]

    def reprices_sent_since(self, since: datetime) -> int:
        return sum(
            1 for r in self.rows.values() if r.reprice_sent_at and r.reprice_sent_at >= since
        )

    def last_reprice_sent(self, adv_no: str) -> datetime | None:
        times = [
            r.reprice_sent_at
            for r in self.rows.values()
            if r.action.adv_no == adv_no and r.reprice_sent_at
        ]
        return max(times) if times else None

    # market
    def market_reference(
        self, *, asset: str, fiat: str, direction: TradeDirection, payment_method_id: str
    ) -> MarketReference | None:
        found = self.references.get((direction.value, payment_method_id))
        if found is None or found.asset != asset or found.fiat != fiat:
            return None
        return found

    def set_reference(self, ref: MarketReference) -> None:
        self.references[(ref.direction.value, ref.payment_method_id)] = ref


# --- assembly --------------------------------------------------------------------------------


@dataclass
class Harness:
    store: InMemoryStore
    binance: FakeBinance
    clock: Clock
    workflow: MerchantWorkflow
    secret: bytes

    def code(self, offset_steps: int = 0) -> str:
        return totp.totp(self.secret, self.clock() + timedelta(seconds=30 * offset_steps))

    def creds(self, price: str | None = None, *, passphrase: str = PASSPHRASE) -> Credentials:
        return Credentials(passphrase=passphrase, code=self.code(), retyped_price=price)

    async def propose(self, price: str = "3710.00") -> StoredAction:
        return await self.workflow.propose_reprice(
            adv_no=ADV_NO, price=price, payment_method_id="MTNMobileMoney", by=OPERATOR
        )

    async def confirm(self, action: StoredAction, price: str | None = "3710.00") -> StoredAction:
        typed = price if action.kind is ActionKind.REPRICE else None
        return await self.workflow.confirm_and_execute(
            action.public_id, by=OPERATOR, creds=self.creds(typed)
        )

    def next_step(self) -> None:
        """Move the clock to the next TOTP step (a fresh code)."""

        self.clock.advance(30)
        self.store.set_reference(
            reference(
                str(self.store.references[("USER_BUYS_ASSET", "MTNMobileMoney")].best_price),
                age_seconds=0,
            ).model_copy(update={"observed_at": self.clock() - timedelta(seconds=1)})
        )


def harness(
    *,
    binance: FakeBinance | None = None,
    cfg: MerchantConfig | None = None,
    ref: MarketReference | None = None,
    enroll: bool = True,
) -> Harness:
    store = InMemoryStore()
    fake = binance or FakeBinance()
    clock = Clock()
    store.set_reference(ref or reference())
    secret = totp.generate_secret()
    if enroll:
        store.enroll_operator(
            name=OPERATOR, sealed=seal(secret, PASSPHRASE, n=TEST_KDF_N), at=T0, replace=False
        )

    async def no_sleep(_: float) -> None:
        return None

    workflow = MerchantWorkflow(
        store=store, ads=fake, config=cfg or config(), clock=clock, sleep=no_sleep
    )
    return Harness(store, fake, clock, workflow, secret)
