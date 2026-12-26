"""What the merchant workflow needs from storage (Phase 09).

``MerchantRepository`` implements it on PostgreSQL, where migration 0009 enforces the same rules
again (transitions, immutable proposals, one open reprice per ad, one action in flight, the
append-only audit log). Every method is one transaction; any database failure is raised as
:class:`MerchantStoreError` so the workflow can stop safely.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from app.domain.market import TradeDirection
from app.domain.merchant_actions import ActionKind, ActionState, MarketReference
from app.services.merchant.mfa import FailureState, SealedSecret


class MerchantStoreError(RuntimeError):
    """The database could not complete a merchant step (nothing after it may be sent)."""


class StaleStateError(MerchantStoreError):
    """The action was not in the expected state: another process moved it, or a replay."""


class LockedError(MerchantStoreError):
    """Too many failed attempts: the operator is locked out for now."""


class ReplayError(MerchantStoreError):
    """A TOTP time step at or before the last accepted one."""


@dataclass(frozen=True, slots=True)
class OperatorRecord:
    id: int
    name: str
    sealed: SealedSecret
    last_totp_step: int | None
    failures: FailureState
    enrolled_at: datetime


@dataclass(frozen=True, slots=True)
class NewAction:
    kind: ActionKind
    adv_no: str
    side: str
    asset: str
    fiat: str
    payment_method_id: str | None
    publish_after: bool
    original_status: str
    current_price: Decimal
    new_price: Decimal | None
    reference: MarketReference | None
    guardrails: dict[str, Any] | None
    ad_read: dict[str, Any]
    ad_fingerprint: str
    request_body: dict[str, Any] | None
    body_sha256: str | None
    dry_run: bool
    proposed_by: str
    proposed_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class StoredAction:
    id: int
    public_id: str
    kind: ActionKind
    state: ActionState
    adv_no: str
    side: str
    asset: str
    fiat: str
    payment_method_id: str | None
    publish_after: bool
    original_status: str
    current_price: Decimal
    new_price: Decimal | None
    reference_price: Decimal | None
    ad_read: dict[str, Any]
    ad_fingerprint: str
    request_body: dict[str, Any] | None
    body_sha256: str | None
    dry_run: bool
    proposed_by: str
    proposed_at: datetime
    expires_at: datetime
    confirmed_by: str | None
    confirmed_at: datetime | None
    outcome_code: str | None
    outcome_detail: str | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class StoredEvent:
    id: int
    action_id: int | None
    at: datetime
    event: str
    state: str | None
    actor: str
    detail: dict[str, Any]


class MerchantStore(Protocol):
    # kill switch ------------------------------------------------------------------------
    def kill_switch_on(self) -> bool: ...
    def set_kill_switch(self, *, on: bool, by: str, reason: str, at: datetime) -> None: ...

    # operator -----------------------------------------------------------------------------
    def active_operator(self) -> OperatorRecord | None: ...
    def enroll_operator(
        self, *, name: str, sealed: SealedSecret, at: datetime, replace: bool
    ) -> OperatorRecord: ...
    def record_auth_failure(self, operator_id: int, at: datetime) -> FailureState:
        """Count one failure on the freshly locked operator row; return the new state."""
        ...

    def consume_step(self, operator_id: int, step: int, *, at: datetime, purpose: str) -> None: ...

    # actions ------------------------------------------------------------------------------
    def insert_action(self, action: NewAction) -> StoredAction: ...
    def get_action(self, public_id: str) -> StoredAction | None: ...
    def list_actions(self, limit: int) -> list[StoredAction]: ...
    def open_actions(self, adv_no: str) -> list[StoredAction]: ...
    def confirm_action(
        self, action_id: int, *, operator_id: int, step: int, by: str, at: datetime
    ) -> StoredAction: ...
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
    ) -> StoredAction: ...
    def add_event(
        self,
        action_id: int | None,
        *,
        event: str,
        state: ActionState | None,
        actor: str,
        detail: dict[str, Any],
        at: datetime,
    ) -> None: ...
    def events(self, action_id: int) -> list[StoredEvent]: ...
    def reprices_sent_since(self, since: datetime) -> int: ...
    def last_reprice_sent(self, adv_no: str) -> datetime | None: ...

    # market -------------------------------------------------------------------------------
    def market_reference(
        self, *, asset: str, fiat: str, direction: TradeDirection, payment_method_id: str
    ) -> MarketReference | None: ...
