"""PostgreSQL implementation of :class:`MerchantStore` (Phase 09, migration 0009).

Every method is one transaction. State changes lock the action row (``SELECT … FOR UPDATE``),
check the expected state, and write the new state and its audit event together, so a replayed or
concurrent confirmation fails instead of running twice. Database errors become
:class:`MerchantStoreError`; the workflow then sends nothing further.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from psycopg import errors as pg_errors
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import (
    MarketSnapshot,
    MerchantActionRecord,
    MerchantControl,
    MerchantEvent,
    MerchantOperator,
)
from app.database.session import Database
from app.domain.market import TradeDirection
from app.domain.merchant_actions import (
    IN_FLIGHT,
    ActionKind,
    ActionState,
    MarketReference,
    canonical_json,
    ensure_transition,
)
from app.services.merchant.mfa import FailureState, SealedSecret, after_failure, is_locked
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

PROVIDER_ID = "binance"


def _unique_violation(exc: BaseException) -> bool:
    """Only a unique index means "another action holds the slot"; other integrity errors do not."""

    cause = exc.__cause__
    return isinstance(cause, IntegrityError) and isinstance(cause.orig, pg_errors.UniqueViolation)


def json_safe(value: Any) -> Any:
    """Decimals as exact strings, for JSONB (audit copies only; hashes use the raw values)."""

    return json.loads(canonical_json(value))


def _stored(row: MerchantActionRecord) -> StoredAction:
    return StoredAction(
        id=row.id,
        public_id=str(row.public_id),
        kind=ActionKind(row.kind),
        state=ActionState(row.state),
        adv_no=row.adv_no,
        side=row.side,
        asset=row.asset_code,
        fiat=row.fiat_code,
        payment_method_id=row.payment_method_id,
        publish_after=row.publish_after,
        original_status=row.original_status,
        current_price=row.current_price,
        new_price=row.new_price,
        reference_price=row.reference_price,
        ad_read=dict(row.ad_read),
        ad_fingerprint=row.ad_fingerprint,
        request_body=None if row.request_body is None else dict(row.request_body),
        body_sha256=row.body_sha256,
        dry_run=row.dry_run,
        proposed_by=row.proposed_by,
        proposed_at=row.proposed_at,
        expires_at=row.expires_at,
        confirmed_by=row.confirmed_by,
        confirmed_at=row.confirmed_at,
        outcome_code=row.outcome_code,
        outcome_detail=row.outcome_detail,
        finished_at=row.finished_at,
    )


def _operator(row: MerchantOperator) -> OperatorRecord:
    return OperatorRecord(
        id=row.id,
        name=row.name,
        sealed=SealedSecret(
            ciphertext=bytes(row.totp_ciphertext),
            salt=bytes(row.kdf_salt),
            n=row.kdf_n,
            r=row.kdf_r,
            p=row.kdf_p,
        ),
        last_totp_step=row.last_totp_step,
        failures=FailureState(tuple(row.recent_failures or ()), row.locked_until),
        enrolled_at=row.enrolled_at,
    )


TERMINAL_CLEARS_FINISH = frozenset(IN_FLIGHT | {ActionState.PROPOSED})


class MerchantRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @contextmanager
    def _tx(self) -> Iterator[Session]:
        try:
            with self._db.transaction() as session:
                yield session
        except MerchantStoreError:
            raise
        except SQLAlchemyError as exc:
            raise MerchantStoreError(f"database error: {type(exc).__name__}") from exc

    @staticmethod
    def _event(
        session: Session,
        action_id: int | None,
        *,
        event: str,
        state: str | None,
        actor: str,
        detail: dict[str, Any],
        at: datetime,
    ) -> None:
        session.add(
            MerchantEvent(
                action_id=action_id,
                at=at,
                event=event,
                state=state,
                actor=actor,
                detail=json_safe(detail),
            )
        )

    # --- kill switch -------------------------------------------------------------------
    def kill_switch_on(self) -> bool:
        """Fail closed: a missing row or any error counts as ON."""

        try:
            with self._tx() as session:
                row = session.get(MerchantControl, 1)
                return True if row is None else bool(row.kill_switch)
        except MerchantStoreError:
            return True

    def set_kill_switch(self, *, on: bool, by: str, reason: str, at: datetime) -> None:
        with self._tx() as session:
            row = session.get(MerchantControl, 1, with_for_update=True)
            if row is None:
                raise MerchantStoreError("merchant_controls row is missing")
            row.kill_switch = on
            row.changed_at = at
            row.changed_by = by
            row.reason = reason[:300]
            self._event(
                session,
                None,
                event="KILL_SWITCH_ON" if on else "KILL_SWITCH_OFF",
                state=None,
                actor=by,
                detail={"reason": reason[:300]},
                at=at,
            )

    # --- operator ------------------------------------------------------------------------
    def active_operator(self) -> OperatorRecord | None:
        with self._tx() as session:
            row = session.execute(
                select(MerchantOperator).where(MerchantOperator.revoked_at.is_(None))
            ).scalar_one_or_none()
            return None if row is None else _operator(row)

    def enroll_operator(
        self, *, name: str, sealed: SealedSecret, at: datetime, replace: bool
    ) -> OperatorRecord:
        with self._tx() as session:
            current = session.execute(
                select(MerchantOperator)
                .where(MerchantOperator.revoked_at.is_(None))
                .with_for_update()
            ).scalar_one_or_none()
            if current is not None:
                if not replace:
                    raise MerchantStoreError("an operator is already enrolled")
                current.revoked_at = at
                session.flush()
            row = MerchantOperator(
                name=name,
                totp_ciphertext=sealed.ciphertext,
                kdf_salt=sealed.salt,
                kdf_n=sealed.n,
                kdf_r=sealed.r,
                kdf_p=sealed.p,
                recent_failures=[],
                enrolled_at=at,
            )
            session.add(row)
            session.flush()
            self._event(
                session,
                None,
                event="OPERATOR_ENROLLED",
                state=None,
                actor=name,
                detail={"replaced": current is not None},
                at=at,
            )
            return _operator(row)

    def record_auth_failure(self, operator_id: int, at: datetime) -> FailureState:
        """Computed from the locked row, so concurrent failures all count."""

        with self._tx() as session:
            row = session.get(MerchantOperator, operator_id, with_for_update=True)
            if row is None:
                raise MerchantStoreError("operator not found")
            state = after_failure(
                FailureState(tuple(row.recent_failures or ()), row.locked_until), at
            )
            row.recent_failures = list(state.recent)
            row.locked_until = state.locked_until
            self._event(
                session,
                None,
                event="AUTH_FAILED",
                state=None,
                actor=row.name,
                detail={
                    "failed_attempts": state.failed_attempts,
                    "locked": is_locked(state, at),
                },
                at=at,
            )
            return state

    @staticmethod
    def _take_step(session: Session, operator_id: int, step: int, at: datetime) -> MerchantOperator:
        row = session.get(MerchantOperator, operator_id, with_for_update=True)
        if row is None or row.revoked_at is not None:
            raise MerchantStoreError("operator not found or revoked")
        # Re-checked on the locked row: a lockout set by a concurrent failure still applies.
        if row.locked_until is not None and at < row.locked_until:
            raise LockedError("too many failed attempts: try again later")
        if row.last_totp_step is not None and step <= row.last_totp_step:
            raise ReplayError("this code was already used")
        row.last_totp_step = step
        row.recent_failures = []
        row.locked_until = None
        return row

    def consume_step(self, operator_id: int, step: int, *, at: datetime, purpose: str) -> None:
        with self._tx() as session:
            row = self._take_step(session, operator_id, step, at)
            self._event(
                session,
                None,
                event="AUTH_OK",
                state=None,
                actor=row.name,
                detail={"purpose": purpose},
                at=at,
            )

    # --- actions ---------------------------------------------------------------------------
    def insert_action(self, action: NewAction) -> StoredAction:
        reference = action.reference
        row = MerchantActionRecord(
            public_id=str(uuid.uuid4()),
            kind=action.kind.value,
            state=ActionState.PROPOSED.value,
            adv_no=action.adv_no,
            side=action.side,
            asset_code=action.asset,
            fiat_code=action.fiat,
            payment_method_id=action.payment_method_id,
            publish_after=action.publish_after,
            original_status=action.original_status,
            current_price=action.current_price,
            new_price=action.new_price,
            reference_price=None if reference is None else reference.best_price,
            reference_snapshot_id=None if reference is None else reference.snapshot_id,
            reference_observed_at=None if reference is None else reference.observed_at,
            guardrails=None if action.guardrails is None else json_safe(action.guardrails),
            ad_read=json_safe(action.ad_read),
            ad_fingerprint=action.ad_fingerprint,
            request_body=None if action.request_body is None else json_safe(action.request_body),
            body_sha256=action.body_sha256,
            dry_run=action.dry_run,
            proposed_by=action.proposed_by,
            proposed_at=action.proposed_at,
            expires_at=action.expires_at,
            updated_at=action.proposed_at,
        )
        try:
            with self._tx() as session:
                session.add(row)
                session.flush()
                self._event(
                    session,
                    row.id,
                    event="PROPOSED",
                    state=row.state,
                    actor=action.proposed_by,
                    detail={
                        "kind": action.kind.value,
                        "adv_no": action.adv_no,
                        "new_price": action.new_price,
                        "body_sha256": action.body_sha256,
                        "guardrails": action.guardrails,
                        "dry_run": action.dry_run,
                    },
                    at=action.proposed_at,
                )
                return _stored(row)
        except MerchantStoreError as exc:
            if _unique_violation(exc):
                raise StaleStateError("another reprice of this ad is already open") from exc
            raise

    def get_action(self, public_id: str) -> StoredAction | None:
        try:
            uuid.UUID(public_id)
        except ValueError:
            return None
        with self._tx() as session:
            row = session.execute(
                select(MerchantActionRecord).where(MerchantActionRecord.public_id == public_id)
            ).scalar_one_or_none()
            return None if row is None else _stored(row)

    def list_actions(self, limit: int) -> list[StoredAction]:
        with self._tx() as session:
            rows = session.execute(
                select(MerchantActionRecord).order_by(desc(MerchantActionRecord.id)).limit(limit)
            ).scalars()
            return [_stored(r) for r in rows]

    def open_actions(self, adv_no: str) -> list[StoredAction]:
        from app.domain.merchant_actions import OPEN_STATES

        with self._tx() as session:
            rows = session.execute(
                select(MerchantActionRecord).where(
                    MerchantActionRecord.adv_no == adv_no,
                    MerchantActionRecord.state.in_([s.value for s in OPEN_STATES]),
                )
            ).scalars()
            return [_stored(r) for r in rows]

    def confirm_action(
        self, action_id: int, *, operator_id: int, step: int, by: str, at: datetime
    ) -> StoredAction:
        """Consume the TOTP step and move PROPOSED → CONFIRMED in one transaction."""

        try:
            with self._tx() as session:
                self._take_step(session, operator_id, step, at)
                row = session.get(MerchantActionRecord, action_id, with_for_update=True)
                if row is None or row.state != ActionState.PROPOSED.value:
                    raise StaleStateError("the action is no longer awaiting confirmation")
                row.state = ActionState.CONFIRMED.value
                row.confirmed_by = by
                row.confirmed_at = at
                row.totp_step = step
                row.updated_at = at
                self._event(
                    session,
                    row.id,
                    event="CONFIRMED",
                    state=row.state,
                    actor=by,
                    detail={"totp_step": step},
                    at=at,
                )
                session.flush()
                return _stored(row)
        except MerchantStoreError as exc:
            if _unique_violation(exc):
                raise StaleStateError("another action is already executing") from exc
            raise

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
        with self._tx() as session:
            row = session.get(MerchantActionRecord, action_id, with_for_update=True)
            if row is None or row.state != expected.value:
                raise StaleStateError(
                    f"expected {expected.value}, found {None if row is None else row.state}"
                )
            row.state = target.value
            row.updated_at = at
            if outcome_code is not None:
                row.outcome_code = outcome_code[:40]
            if outcome_detail is not None:
                row.outcome_detail = outcome_detail[:300]
            if reprice_sent:
                row.reprice_sent_at = at
            if target not in TERMINAL_CLEARS_FINISH:
                row.finished_at = at
            self._event(
                session,
                row.id,
                event=target.value,
                state=target.value,
                actor=actor,
                detail={**detail, "from": expected.value, "outcome_code": outcome_code},
                at=at,
            )
            session.flush()
            return _stored(row)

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
        with self._tx() as session:
            self._event(
                session,
                action_id,
                event=event,
                state=None if state is None else state.value,
                actor=actor,
                detail=detail,
                at=at,
            )

    def events(self, action_id: int) -> list[StoredEvent]:
        with self._tx() as session:
            rows = session.execute(
                select(MerchantEvent)
                .where(MerchantEvent.action_id == action_id)
                .order_by(MerchantEvent.id)
            ).scalars()
            return [
                StoredEvent(r.id, r.action_id, r.at, r.event, r.state, r.actor, dict(r.detail))
                for r in rows
            ]

    def reprices_sent_since(self, since: datetime) -> int:
        with self._tx() as session:
            count: int = session.execute(
                select(func.count()).where(MerchantActionRecord.reprice_sent_at >= since)
            ).scalar_one()
            return count

    def last_reprice_sent(self, adv_no: str) -> datetime | None:
        with self._tx() as session:
            last: datetime | None = session.execute(
                select(func.max(MerchantActionRecord.reprice_sent_at)).where(
                    MerchantActionRecord.adv_no == adv_no
                )
            ).scalar_one()
            return last

    # --- market reference --------------------------------------------------------------------
    def market_reference(
        self, *, asset: str, fiat: str, direction: TradeDirection, payment_method_id: str
    ) -> MarketReference | None:
        """The newest successful snapshot of this series, LIVE or not (the guard checks mode)."""

        with self._tx() as session:
            row = session.execute(
                select(MarketSnapshot)
                .where(
                    MarketSnapshot.provider_id == PROVIDER_ID,
                    MarketSnapshot.asset_code == asset,
                    MarketSnapshot.fiat_code == fiat,
                    MarketSnapshot.direction == direction.value,
                    MarketSnapshot.payment_method_id == payment_method_id,
                    MarketSnapshot.status == "OK",
                    MarketSnapshot.best_price.is_not(None),
                )
                .order_by(desc(MarketSnapshot.observed_at))
                .limit(1)
            ).scalar_one_or_none()
            if row is None or row.best_price is None:
                return None
            return MarketReference(
                snapshot_id=row.id,
                direction=TradeDirection(row.direction),
                payment_method_id=row.payment_method_id,
                asset=row.asset_code,
                fiat=row.fiat_code,
                best_price=row.best_price,
                observed_at=row.observed_at,
                data_mode=row.data_mode,
            )
