"""Propose → confirm (MFA) → execute, offline-first (Phase 09, ADR 0022 §3, ADR 0023).

The workflow is **not atomic**: Binance and the database can each fail between any two steps.
So every step is persisted *before* the write it leads to, a write is sent at most once, and
every failure ends in a state that keeps the ad safe:

* before any write: a failed check → ``ABORTED`` (nothing sent, the ad untouched);
* after the ad went offline: any failure → ``HELD_OFFLINE`` (never republished);
* a write whose result is uncertain → ``UNKNOWN`` (never resent; the operator resolves it);
* once a publish was attempted, anything unexpected → ``FAILSAFE``: one Offline write, then
  ``FAILSAFE_OFFLINE`` or ``FAILSAFE_FAILED`` (kill switch set, operator alerted).

**Emergency containment** (``GO_OFFLINE``) is permitted: it needs the operator's MFA like any
action, is never blocked by the kill switch, the daily cap or an open reprice on the same ad,
and never changes a price or publishes. The automatic fail-safe Offline is the only write sent
without its own confirmation; it is covered by the confirmation of the reprice it protects.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol
from zoneinfo import ZoneInfo

from app.domain.ledger_sources import KeyPermissions
from app.domain.merchant_actions import (
    IN_FLIGHT,
    NEEDS_RESOLUTION,
    VOLATILE_FIELDS,
    ActionKind,
    ActionState,
    AdChangeError,
    AdRead,
    AdStatus,
    PriceFormatError,
    PriceLimits,
    StatusCodes,
    body_changes,
    build_reprice_body,
    canonical_sha256,
    check_price,
    merchant_key_problems,
    parse_price,
    same_price,
)
from app.domain.totp import verify as verify_totp
from app.providers.binance_merchant.provider import WriteReport, WriteResult
from app.providers.errors import ProviderError
from app.services.merchant.mfa import (
    MfaError,
    is_locked,
    unseal,
)
from app.services.merchant.store import (
    LockedError,
    MerchantStore,
    MerchantStoreError,
    NewAction,
    OperatorRecord,
    ReplayError,
    StaleStateError,
    StoredAction,
)

logger = logging.getLogger("app.services.merchant")

SYSTEM_ACTOR: Final = "system"
OFFLINE_CONFIRM_READS: Final = 3


class MerchantActionError(Exception):
    """An action was refused or stopped. The message is safe to show the operator."""


class MerchantAdsPort(Protocol):
    @property
    def sends_writes(self) -> bool: ...
    async def key_permissions(self) -> KeyPermissions: ...
    async def list_ads(self) -> list[AdRead]: ...
    async def ad_detail(self, adv_no: str) -> AdRead: ...
    async def reprice_offline_ad(self, ad: AdRead, body: dict[str, Any]) -> WriteReport: ...
    async def set_online(self, adv_no: str, codes: StatusCodes) -> WriteReport: ...
    async def set_offline(self, adv_no: str, codes: StatusCodes) -> WriteReport: ...


@dataclass(frozen=True, slots=True)
class MerchantConfig:
    status_codes: StatusCodes | None
    limits: PriceLimits
    daily_cap: int
    min_interval: timedelta
    validity: timedelta
    dry_run: bool
    write_flag: str | None
    timezone: str
    read_spacing_seconds: float = 1.0


@dataclass(frozen=True, slots=True)
class Credentials:
    """What the operator typed. Never stored or logged."""

    passphrase: str
    code: str
    retyped_price: str | None = None


class _ContainError(Exception):
    """Internal: stop and run the fail-safe Offline."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def proposed_price(action: StoredAction) -> Decimal | None:
    """The new price exactly as proposed and hashed, or None when the stored copies disagree.

    Storage widens the numeric column's scale (``3710.00`` comes back as
    ``3710.000000000000000000``), which would change the body's hash and its decimal places. The
    stored request body keeps the price as written; it must equal the numeric column exactly.
    """

    if action.new_price is None or action.request_body is None:
        return None
    written = action.request_body.get("price")
    if not isinstance(written, (str, Decimal)):
        return None
    try:
        price = parse_price(str(written))
    except PriceFormatError:
        return None
    return price if same_price(price, action.new_price) else None


def authenticate(
    store: MerchantStore, operator: OperatorRecord, creds: Credentials, now: datetime
) -> int:
    """The accepted TOTP step. Failures are counted; 5 in 15 minutes lock for 15 minutes.

    The step is only *checked* here; the caller consumes it in the same transaction as the
    change it authorises, so a code works once.
    """

    if is_locked(operator.failures, now):
        raise MerchantActionError("too many failed attempts: try again later")
    try:
        secret = unseal(operator.sealed, creds.passphrase)
        step = verify_totp(secret, creds.code, now, after_step=operator.last_totp_step)
        if step is None:
            raise MfaError("the passphrase or the code is not correct")
    except MfaError as exc:
        failures = store.record_auth_failure(operator.id, now)
        if is_locked(failures, now):
            raise MerchantActionError(f"{exc}; too many failed attempts: locked for now") from exc
        raise MerchantActionError(str(exc)) from exc
    return step


def consume(
    store: MerchantStore, operator_id: int, step: int, *, at: datetime, purpose: str
) -> None:
    """Consume an accepted step; a lockout set meanwhile (another process) still refuses."""

    try:
        store.consume_step(operator_id, step, at=at, purpose=purpose)
    except LockedError as exc:
        raise MerchantActionError(str(exc)) from exc
    except ReplayError as exc:
        raise MerchantActionError(f"not accepted: {exc}") from exc


class MerchantWorkflow:
    def __init__(
        self,
        *,
        store: MerchantStore,
        ads: MerchantAdsPort,
        config: MerchantConfig,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._ads = ads
        self._config = config
        self._clock = clock
        self._sleep = sleep

    # =====================================================================================
    # proposals
    # =====================================================================================
    def _codes(self) -> StatusCodes:
        codes = self._config.status_codes
        if codes is None:
            raise MerchantActionError(
                "the Binance ad status codes are not verified yet (MERCHANT_STATUS_*_CODE, "
                "ADR 0022 §9 gate 4): no action can run"
            )
        return codes

    async def _check_key(self) -> None:
        try:
            permissions = await self._ads.key_permissions()
        except ProviderError as exc:
            raise MerchantActionError(f"the merchant key could not be checked: {exc.code}") from exc
        problems = merchant_key_problems(
            permissions.flags,
            ip_restricted=permissions.ip_restricted,
            write_flag=self._config.write_flag,
        )
        if problems:
            raise MerchantActionError("unsafe merchant key: " + "; ".join(problems))

    async def _check_key_for_containment(self, action_id: int | None, actor: str) -> None:
        """Containment (Offline) is never blocked: a failed key check is recorded, not fatal.

        An Offline request uses no dangerous permission; refusing it would only keep an ad
        online that the operator wants offline.
        """

        try:
            await self._check_key()
        except MerchantActionError as exc:
            logger.critical(
                "merchant key check failed before an Offline", extra={"error": str(exc)}
            )
            self._store.add_event(
                action_id,
                event="KEY_CHECK_FAILED",
                state=None,
                actor=actor,
                detail={"error": str(exc), "write": "set_offline", "blocked": False},
                at=self._clock(),
            )

    async def _read(self, adv_no: str) -> AdRead:
        try:
            return await self._ads.ad_detail(adv_no)
        except ProviderError as exc:
            raise MerchantActionError(f"the ad could not be read: {exc.code}") from exc

    def _open_reprice(self, adv_no: str) -> StoredAction | None:
        for action in self._store.open_actions(adv_no):
            if action.kind is ActionKind.REPRICE or action.state in NEEDS_RESOLUTION:
                return action
        return None

    async def propose_reprice(
        self, *, adv_no: str, price: str, payment_method_id: str, by: str
    ) -> StoredAction:
        codes = self._codes()
        try:
            new_price = parse_price(price)
        except PriceFormatError as exc:
            raise MerchantActionError(str(exc)) from exc
        if self._store.kill_switch_on():
            raise MerchantActionError("the kill switch is on: no reprice can be proposed")
        blocking = self._open_reprice(adv_no)
        if blocking is not None:
            raise MerchantActionError(
                f"action {blocking.public_id} on this ad is {blocking.state.value}: "
                "finish, cancel or resolve it first"
            )
        await self._check_key()
        ad = await self._read(adv_no)
        status = ad.status(codes)
        if status is AdStatus.UNKNOWN:
            raise MerchantActionError("the ad's status is not a verified Online/Offline code")
        now = self._clock()
        reference = self._store.market_reference(
            asset=ad.asset,
            fiat=ad.fiat,
            direction=ad.side.market_direction,
            payment_method_id=payment_method_id,
        )
        guard = check_price(
            ad=ad,
            current_price=ad.price,
            new_price=new_price,
            payment_method_id=payment_method_id,
            reference=reference,
            limits=self._config.limits,
            now=now,
        )
        if not guard.passed:
            self._store.add_event(
                None,
                event="PROPOSAL_REFUSED",
                state=None,
                actor=by,
                detail={"adv_no": adv_no, "new_price": new_price, **guard.summary()},
                at=now,
            )
            raise MerchantActionError(
                "guardrails refused the price: " + ", ".join(f.value for f in guard.failures)
            )
        try:
            body = build_reprice_body(ad, new_price)
        except AdChangeError as exc:
            raise MerchantActionError(str(exc)) from exc
        if body_changes(ad, body) != {"price"}:
            raise MerchantActionError("the reprice body would change more than the price")
        assert reference is not None  # guard passed, so a reference exists
        return self._store.insert_action(
            NewAction(
                kind=ActionKind.REPRICE,
                adv_no=ad.adv_no,
                side=ad.side.value,
                asset=ad.asset,
                fiat=ad.fiat,
                payment_method_id=payment_method_id,
                publish_after=status is AdStatus.ONLINE,
                original_status=status.value,
                current_price=ad.price,
                new_price=new_price,
                reference=reference,
                guardrails=guard.summary(),
                ad_read=ad.raw,
                ad_fingerprint=ad.fingerprint(include_price=True),
                request_body=body,
                body_sha256=canonical_sha256(body),
                dry_run=self._effective_dry_run(False),
                proposed_by=by,
                proposed_at=now,
                expires_at=now + self._config.validity,
            )
        )

    async def propose_offline(self, *, adv_no: str, by: str) -> StoredAction:
        """Emergency containment. Allowed with the kill switch on and with a reprice open.

        It sets the kill switch first, so a reprice running at the same time stops at its next
        check (always made right before publishing) instead of publishing over the Offline.
        """

        codes = self._codes()
        self._store.set_kill_switch(
            on=True, by=by, reason=f"emergency offline of ad {adv_no}", at=self._clock()
        )
        await self._check_key_for_containment(None, by)
        ad = await self._read(adv_no)
        status = ad.status(codes)
        if status is AdStatus.UNKNOWN:
            raise MerchantActionError(
                "the ad's status is not a verified code; take it offline in the Binance app"
            )
        now = self._clock()
        for action in self._store.open_actions(adv_no):
            if action.state is ActionState.PROPOSED:
                self._store.transition(
                    action.id,
                    expected=ActionState.PROPOSED,
                    target=ActionState.CANCELLED,
                    at=now,
                    actor=by,
                    detail={"reason": "emergency offline proposed"},
                    outcome_code="SUPERSEDED_BY_OFFLINE",
                )
        return self._store.insert_action(
            NewAction(
                kind=ActionKind.GO_OFFLINE,
                adv_no=ad.adv_no,
                side=ad.side.value,
                asset=ad.asset,
                fiat=ad.fiat,
                payment_method_id=None,
                publish_after=False,
                original_status=status.value,
                current_price=ad.price,
                new_price=None,
                reference=None,
                guardrails=None,
                ad_read=ad.raw,
                ad_fingerprint=ad.fingerprint(include_price=True),
                request_body=None,
                body_sha256=None,
                dry_run=self._effective_dry_run(False),
                proposed_by=by,
                proposed_at=now,
                expires_at=now + self._config.validity,
            )
        )

    def cancel(self, public_id: str, *, by: str) -> StoredAction:
        action = self._get(public_id)
        return self._store.transition(
            action.id,
            expected=ActionState.PROPOSED,
            target=ActionState.CANCELLED,
            at=self._clock(),
            actor=by,
            detail={},
            outcome_code="CANCELLED_BY_OPERATOR",
        )

    def resolve(self, public_id: str, *, by: str, note: str) -> StoredAction:
        """Close an UNKNOWN or fail-safe outcome after checking the ad in the Binance app.

        It never publishes anything; it only lets new actions on this ad be proposed.
        """

        action = self._get(public_id)
        if action.state not in NEEDS_RESOLUTION:
            raise MerchantActionError(f"only {sorted(s.value for s in NEEDS_RESOLUTION)} resolve")
        if not note.strip():
            raise MerchantActionError("give a note describing what the Binance app shows")
        return self._store.transition(
            action.id,
            expected=action.state,
            target=ActionState.RESOLVED,
            at=self._clock(),
            actor=by,
            detail={"note": note[:300]},
            outcome_detail=note[:300],
        )

    def recover(self, public_id: str, *, by: str, note: str) -> StoredAction:
        """Close an action whose run died in flight (crash, lost connection). Sends nothing.

        A run that never left CONFIRMED sent nothing: ABORTED. A run that died while checking
        or in the fail-safe may have left the ad online: UNKNOWN or FAILSAFE_FAILED, which the
        operator then resolves after checking the Binance app.
        """

        action = self._get(public_id)
        if action.state not in IN_FLIGHT:
            raise MerchantActionError("only an action stuck in flight can be recovered")
        if self._clock() < action.expires_at:
            raise MerchantActionError("the action may still be running: wait for it to expire")
        if not note.strip():
            raise MerchantActionError("give a note describing what the Binance app shows")
        target = {
            ActionState.CONFIRMED: ActionState.ABORTED,
            ActionState.FAILSAFE: ActionState.FAILSAFE_FAILED,
        }.get(action.state, ActionState.UNKNOWN)
        return self._store.transition(
            action.id,
            expected=action.state,
            target=target,
            at=self._clock(),
            actor=by,
            detail={"note": note[:300], "recovered": True},
            outcome_code="RECOVERED",
            outcome_detail=note[:300],
        )

    def _get(self, public_id: str) -> StoredAction:
        action = self._store.get_action(public_id)
        if action is None:
            raise MerchantActionError("no such action")
        return action

    def _effective_dry_run(self, stored: bool) -> bool:
        return stored or self._config.dry_run or not self._ads.sends_writes

    # =====================================================================================
    # authentication
    # =====================================================================================
    def authenticate(self, operator: OperatorRecord, creds: Credentials) -> int:
        return authenticate(self._store, operator, creds, self._clock())

    def _operator(self, by: str) -> OperatorRecord:
        operator = self._store.active_operator()
        if operator is None:
            raise MerchantActionError("no operator is enrolled (scripts.merchant mfa enroll)")
        if operator.name != by:
            raise MerchantActionError("--by must name the enrolled operator")
        return operator

    def clear_kill_switch(self, *, by: str, reason: str, creds: Credentials) -> None:
        operator = self._operator(by)
        step = self.authenticate(operator, creds)
        now = self._clock()
        consume(self._store, operator.id, step, at=now, purpose="kill switch off")
        self._store.set_kill_switch(on=False, by=by, reason=reason, at=now)

    # =====================================================================================
    # confirm and execute
    # =====================================================================================
    async def confirm_and_execute(
        self, public_id: str, *, by: str, creds: Credentials
    ) -> StoredAction:
        action = self._get(public_id)
        if action.state is not ActionState.PROPOSED:
            raise MerchantActionError(f"the action is {action.state.value}, not PROPOSED")
        now = self._clock()
        if now >= action.expires_at:
            self._store.transition(
                action.id,
                expected=ActionState.PROPOSED,
                target=ActionState.EXPIRED,
                at=now,
                actor=by,
                detail={},
                outcome_code="EXPIRED",
            )
            raise MerchantActionError("the proposal expired: propose again")
        if action.kind is ActionKind.REPRICE:
            if creds.retyped_price is None or action.new_price is None:
                raise MerchantActionError("type the new price again to confirm")
            try:
                typed = parse_price(creds.retyped_price)
            except PriceFormatError as exc:
                raise MerchantActionError(f"the typed price is not valid: {exc}") from exc
            if not same_price(typed, action.new_price):
                raise MerchantActionError("the typed price differs from the proposal")
        operator = self._operator(by)
        step = self.authenticate(operator, creds)
        try:
            confirmed = self._store.confirm_action(
                action.id, operator_id=operator.id, step=step, by=by, at=self._clock()
            )
        except (StaleStateError, ReplayError, LockedError) as exc:
            raise MerchantActionError(f"not confirmed: {exc}") from exc
        return await self.execute(confirmed)

    async def execute(self, action: StoredAction) -> StoredAction:
        if action.state is not ActionState.CONFIRMED:
            raise MerchantActionError("only a confirmed action can run")
        run = _Run(self, action)
        return await run.go()


class _Run:
    """One execution of one confirmed action. Holds the 'a publish may be live' flag."""

    def __init__(self, workflow: MerchantWorkflow, action: StoredAction) -> None:
        self.w = workflow
        self.action = action
        self.codes = workflow._codes()
        self.exposed = False  # a publish was attempted: the ad may be online
        self.contained = False  # the one fail-safe Offline was attempted (never send another)
        self.new_price: Decimal | None = None  # the price as proposed (see proposed_price)

    # --- helpers ---------------------------------------------------------------------------
    def now(self) -> datetime:
        return self.w._clock()

    def move(
        self,
        target: ActionState,
        code: str | None = None,
        detail: dict[str, Any] | None = None,
        *,
        reprice_sent: bool = False,
    ) -> StoredAction:
        self.action = self.w._store.transition(
            self.action.id,
            expected=self.action.state,
            target=target,
            at=self.now(),
            actor=SYSTEM_ACTOR,
            detail=detail or {},
            outcome_code=code,
            reprice_sent=reprice_sent,
        )
        return self.action

    def note(self, event: str, detail: dict[str, Any]) -> None:
        self.w._store.add_event(
            self.action.id,
            event=event,
            state=self.action.state,
            actor=SYSTEM_ACTOR,
            detail=detail,
            at=self.now(),
        )

    async def read(self) -> AdRead | None:
        try:
            ad = await self.w._ads.ad_detail(self.action.adv_no)
        except ProviderError as exc:
            self.note("READ_FAILED", {"error": exc.code})
            return None
        self.note(
            "READ",
            {"status_code": ad.status_code, "price": ad.price, "fingerprint": ad.fingerprint()},
        )
        return ad

    def same_proposal_fields(self, ad: AdRead) -> bool:
        """Every stable field except price equals the proposal's read."""

        skip = VOLATILE_FIELDS | {"price"}
        stored = {k: v for k, v in self.action.ad_read.items() if k not in skip}
        return canonical_sha256(ad.stable_fields(include_price=False)) == canonical_sha256(stored)

    async def write(self, label: str, send: Awaitable[WriteReport]) -> WriteResult:
        report = await send
        self.note(
            "WRITE",
            {
                "write": label,
                "result": report.result.value,
                "http_status": report.http_status,
                "code": report.code,
            },
        )
        return report.result

    async def await_offline(self) -> bool:
        for attempt in range(OFFLINE_CONFIRM_READS):
            if attempt:
                await self.w._sleep(self.w._config.read_spacing_seconds)
            ad = await self.read()
            if ad is not None and ad.status(self.codes) is AdStatus.OFFLINE:
                return True
        return False

    async def key_problem(self) -> str | None:
        """The key check before a non-emergency write; a failure stops before sending."""

        try:
            await self.w._check_key()
        except MerchantActionError as exc:
            self.note("KEY_CHECK_FAILED", {"error": str(exc), "blocked": True})
            return "KEY_UNSAFE"
        return None

    async def after_uncertain_write(self, code: str) -> StoredAction:
        """ADR 0022 §3.6: re-read, never resend the uncertain write. Contain only if the ad is
        online at a price this run did not leave it at (anything but the original price)."""

        ad = await self.read()
        if (
            ad is not None
            and ad.status(self.codes) is AdStatus.ONLINE
            and not same_price(ad.price, self.action.current_price)
        ):
            raise _ContainError(f"{code}_ONLINE_AT_OTHER_PRICE")
        return self.move(ActionState.UNKNOWN, code)

    def stop_checks(self) -> str | None:
        if self.now() >= self.action.expires_at:
            return "EXPIRED"
        if self.action.kind is ActionKind.REPRICE and self.w._store.kill_switch_on():
            return "KILL_SWITCH"
        return None

    # --- the run ---------------------------------------------------------------------------
    async def go(self) -> StoredAction:
        try:
            try:
                if self.action.kind is ActionKind.GO_OFFLINE:
                    return await self.go_offline()
                return await self.reprice()
            except _ContainError as contain:
                return await self.failsafe(contain.reason)
        except Exception as exc:  # stop safely on any failure, database or otherwise
            # The database failed mid-run. Send nothing more, except containment if a publish
            # may be live; then stop loudly. The stored state shows where it stopped.
            logger.critical(
                "merchant action stopped by an error",
                extra={
                    "action": self.action.public_id,
                    "state": self.action.state.value,
                    "error": type(exc).__name__,
                },
            )
            if self.exposed and not self.contained:
                await self.emergency_offline_without_store()
            kind = "database error" if isinstance(exc, MerchantStoreError) else "unexpected error"
            raise MerchantActionError(
                f"stopped at {self.action.state.value}: {kind}; check the ad in the Binance app "
                "and run `recover`" + (" (an Offline was attempted)" if self.exposed else "")
            ) from exc

    async def go_offline(self) -> StoredAction:
        ad = await self.read()
        if ad is None:
            return self.move(ActionState.ABORTED, "READ_FAILED")
        status = ad.status(self.codes)
        if status is AdStatus.UNKNOWN:
            return self.move(ActionState.ABORTED, "STATUS_UNKNOWN")
        if status is AdStatus.OFFLINE:
            return self.move(ActionState.OFFLINE_DONE, "ALREADY_OFFLINE")
        if self.w._effective_dry_run(self.action.dry_run):
            self.note("WOULD_SEND", {"write": "set_offline", "adv_no": self.action.adv_no})
            return self.move(ActionState.DRY_RUN_DONE, "DRY_RUN")
        await self.w._check_key_for_containment(self.action.id, SYSTEM_ACTOR)
        self.move(ActionState.TAKING_OFFLINE)
        result = await self.write(
            "set_offline", self.w._ads.set_offline(self.action.adv_no, self.codes)
        )
        if result in (WriteResult.REJECTED, WriteResult.NOT_SENT):
            return self.move(ActionState.REJECTED, f"OFFLINE_{result.value}")
        if result is WriteResult.UNKNOWN:
            return await self.after_uncertain_write("OFFLINE_UNKNOWN")
        if await self.await_offline():
            return self.move(ActionState.OFFLINE_DONE, "OFFLINE")
        return self.move(ActionState.UNKNOWN, "OFFLINE_NOT_CONFIRMED")

    async def reprice(self) -> StoredAction:
        w, action = self.w, self.action
        assert action.payment_method_id is not None
        proposed = proposed_price(action)
        if proposed is None:
            return self.move(ActionState.ABORTED, "STORED_PRICE_MISMATCH")
        new_price: Decimal = proposed
        self.new_price = proposed

        # 1. Pre-send checks (nothing sent yet: any failure is ABORTED).
        stop = self.stop_checks()
        if stop:
            return self.move(ActionState.ABORTED, stop)
        try:
            await w._check_key()
        except MerchantActionError as exc:
            return self.move(ActionState.ABORTED, "KEY_UNSAFE", {"error": str(exc)})
        now = self.now()
        tz = ZoneInfo(w._config.timezone)
        day_start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        if w._store.reprices_sent_since(day_start) >= w._config.daily_cap:
            return self.move(ActionState.ABORTED, "DAILY_CAP")
        last = w._store.last_reprice_sent(action.adv_no)
        if last is not None and now - last < w._config.min_interval:
            return self.move(ActionState.ABORTED, "MIN_INTERVAL")
        ad = await self.read()
        if ad is None:
            return self.move(ActionState.ABORTED, "READ_FAILED")
        status = ad.status(self.codes)
        if status is AdStatus.UNKNOWN or status.value != action.original_status:
            return self.move(ActionState.ABORTED, "STATUS_CHANGED")
        if ad.fingerprint(include_price=True) != action.ad_fingerprint:
            return self.move(ActionState.ABORTED, "AD_CHANGED")
        try:
            body = build_reprice_body(ad, new_price)
        except AdChangeError:
            return self.move(ActionState.ABORTED, "NOT_REPRICEABLE")
        if canonical_sha256(body) != action.body_sha256:
            return self.move(ActionState.ABORTED, "BODY_MISMATCH")
        guard = self.guard(ad, ad.price)
        if guard is not None:
            return self.move(ActionState.ABORTED, "GUARDRAIL", {"failures": guard})
        if w._effective_dry_run(action.dry_run):
            plan = (["set_offline"] if action.publish_after else []) + ["reprice_offline_ad"]
            plan += ["set_online"] if action.publish_after else []
            self.note("WOULD_SEND", {"writes": plan, "body_sha256": action.body_sha256})
            return self.move(ActionState.DRY_RUN_DONE, "DRY_RUN")

        # 2. Take the ad offline (only if it is online).
        if action.publish_after:
            self.move(ActionState.TAKING_OFFLINE)
            result = await self.write("set_offline", w._ads.set_offline(action.adv_no, self.codes))
            if result in (WriteResult.REJECTED, WriteResult.NOT_SENT):
                return self.move(ActionState.REJECTED, f"OFFLINE_{result.value}")
            if result is WriteResult.UNKNOWN:
                return await self.after_uncertain_write("OFFLINE_UNKNOWN")
            if not await self.await_offline():
                return self.move(ActionState.UNKNOWN, "OFFLINE_NOT_CONFIRMED")
            ad = await self.read()
            if ad is None:
                return self.move(ActionState.HELD_OFFLINE, "READ_FAILED")
            if ad.status(self.codes) is not AdStatus.OFFLINE:
                raise _ContainError("ONLINE_BEFORE_REPRICE")
            if not same_price(ad.price, action.current_price) or not self.same_proposal_fields(ad):
                return self.move(ActionState.HELD_OFFLINE, "AD_CHANGED")
            body = build_reprice_body(ad, new_price)
            if canonical_sha256(body) != action.body_sha256:
                return self.move(ActionState.HELD_OFFLINE, "BODY_MISMATCH")

        # 3. Last checks right before the reprice write, on both paths; then reprice.
        not_sent = ActionState.HELD_OFFLINE if action.publish_after else ActionState.ABORTED
        stop = self.stop_checks() or await self.key_problem() or self.stop_checks()
        if stop:
            return self.move(not_sent, stop)
        self.move(ActionState.REPRICING, reprice_sent=True)
        result = await self.write("reprice_offline_ad", w._ads.reprice_offline_ad(ad, body))
        failed = ActionState.HELD_OFFLINE if action.publish_after else ActionState.REJECTED
        if result in (WriteResult.REJECTED, WriteResult.NOT_SENT):
            return self.move(failed, f"REPRICE_{result.value}")
        if result is WriteResult.UNKNOWN:
            return await self.after_uncertain_write("REPRICE_UNKNOWN")

        # 4. Verify the stored price exactly, then re-check the guardrails on fresh data.
        self.move(ActionState.VERIFYING)
        ad = await self.read()
        if ad is None:
            return self.move(ActionState.HELD_OFFLINE, "VERIFY_READ_FAILED")
        if ad.status(self.codes) is not AdStatus.OFFLINE:
            raise _ContainError("NOT_OFFLINE_AFTER_REPRICE")
        if not same_price(ad.price, new_price):
            return self.move(ActionState.HELD_OFFLINE, "PRICE_MISMATCH", {"read": ad.price})
        if not self.same_proposal_fields(ad):
            return self.move(ActionState.HELD_OFFLINE, "AD_CHANGED")
        if not action.publish_after:
            return self.move(ActionState.REPRICED_OFFLINE, "REPRICED")
        stop = self.stop_checks()
        if stop:
            return self.move(ActionState.HELD_OFFLINE, stop)
        guard = self.guard(ad, action.current_price)
        if guard is not None:
            return self.move(ActionState.HELD_OFFLINE, "GUARDRAIL", {"failures": guard})
        stop = await self.key_problem() or self.stop_checks()
        if stop:
            return self.move(ActionState.HELD_OFFLINE, stop)

        # 5. Publish, then check what Binance shows; contain on any doubt.
        self.move(ActionState.PUBLISHING)
        self.exposed = True
        result = await self.write("set_online", w._ads.set_online(action.adv_no, self.codes))
        if result in (WriteResult.REJECTED, WriteResult.NOT_SENT):
            self.exposed = False
            return self.move(ActionState.HELD_OFFLINE, f"PUBLISH_{result.value}")
        if result is WriteResult.UNKNOWN:
            raise _ContainError("PUBLISH_UNKNOWN")
        self.move(ActionState.CHECKING)
        ad = await self.read()
        if ad is None:
            raise _ContainError("CHECK_READ_FAILED")
        if (
            ad.status(self.codes) is not AdStatus.ONLINE
            or not same_price(ad.price, new_price)
            or not self.same_proposal_fields(ad)
        ):
            raise _ContainError("CHECK_MISMATCH")
        published = self.move(ActionState.PUBLISHED, "PUBLISHED")
        self.exposed = False  # only once PUBLISHED is stored: a failure above still contains
        return published

    def guard(self, ad: AdRead, current_price: Decimal) -> list[str] | None:
        w, action = self.w, self.action
        assert self.new_price is not None
        assert action.payment_method_id is not None
        reference = w._store.market_reference(
            asset=ad.asset,
            fiat=ad.fiat,
            direction=ad.side.market_direction,
            payment_method_id=action.payment_method_id,
        )
        result = check_price(
            ad=ad,
            current_price=current_price,
            new_price=self.new_price,
            payment_method_id=action.payment_method_id,
            reference=reference,
            limits=w._config.limits,
            now=self.now(),
        )
        self.note("GUARDRAILS", result.summary())
        return None if result.passed else [f.value for f in result.failures]

    async def failsafe(self, reason: str) -> StoredAction:
        """Exactly one Offline write; never anything else."""

        logger.critical(
            "merchant fail-safe: taking the ad offline",
            extra={"action": self.action.public_id, "reason": reason},
        )
        self.move(ActionState.FAILSAFE, reason)
        await self.w._check_key_for_containment(self.action.id, SYSTEM_ACTOR)
        self.contained = True  # set before sending: a failure while recording never resends
        result = await self.write(
            "failsafe_offline", self.w._ads.set_offline(self.action.adv_no, self.codes)
        )
        if result is WriteResult.OK and await self.await_offline():
            return self.move(ActionState.FAILSAFE_OFFLINE, reason)
        self.w._store.set_kill_switch(
            on=True, by=SYSTEM_ACTOR, reason=f"fail-safe failed ({reason})", at=self.now()
        )
        logger.critical(
            "merchant fail-safe FAILED: take the ad offline in the Binance app now",
            extra={"action": self.action.public_id, "reason": reason},
        )
        return self.move(ActionState.FAILSAFE_FAILED, f"{reason}/{result.value}")

    async def emergency_offline_without_store(self) -> None:
        try:
            report = await self.w._ads.set_offline(self.action.adv_no, self.codes)
            logger.critical(
                "merchant emergency offline after a database error",
                extra={"action": self.action.public_id, "result": report.result.value},
            )
        except Exception as exc:  # containment must never raise past the caller
            logger.critical(
                "merchant emergency offline failed", extra={"error": type(exc).__name__}
            )
