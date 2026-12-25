"""Read models of Phase 07 for the API."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Final

from app.domain.ingestion import SnapshotRecord
from app.domain.ledger import (
    AccountRole,
    AccountType,
    CycleResult,
    CycleState,
    ledger_context,
    normal_balance,
)
from app.domain.ledger import is_fiat as is_fiat_currency
from app.domain.portfolio import ValuationState, conservative_bid, value_holding
from app.domain.precision import RATIO_STORAGE_SCALE, financial_context, quantize
from app.domain.reconciliation import ReconciliationRules
from app.schemas.ledger import (
    AccountView,
    AmountView,
    CurrencyTotal,
    CycleView,
    EntryListView,
    EntryView,
    ExplanationItemView,
    HoldingView,
    MatchItemView,
    OpenItemView,
    PortfolioView,
    PostingView,
    ReconciliationView,
    RecordView,
    TrialBalanceView,
    ValuationView,
)
from app.services.ledger.repository import (
    AccountBalance,
    ReconciliationReport,
    StoredEntry,
    StoredRecord,
)

VALUATION_POLICY: Final = (
    "Conservative bid: the lowest of the per-rail best prices of advertisers buying the asset, "
    "from fresh snapshots only, rounded down to the fiat's minor units (ADR 0019)."
)
PORTFOLIO_LIMITATIONS: Final = (
    "Balances are only as complete as the imported statements and fetched order history.",
    "Valuation uses the top 20 advertisements per rail: a large holding may not sell at that "
    "price.",
    "Unrealised profit is not computed: the ledger records quantities, not a cost basis per lot.",
    "Realised results count closed trade cycles only (every unit bought was sold).",
)


def _amounts(values: Mapping[str, Decimal]) -> list[AmountView]:
    return [AmountView(currency=c, amount=v) for c, v in sorted(values.items())]


def account_view(balance: AccountBalance) -> AccountView:
    a = balance.account
    return AccountView(
        code=a.code,
        name=a.name,
        type=a.type,
        currency=a.currency,
        role=a.role,
        rails=list(a.rails),
        balance=normal_balance(a, balance.net),
        net=balance.net,
        postings=balance.postings,
    )


def entry_view(stored: StoredEntry) -> EntryView:
    e = stored.entry
    return EntryView(
        id=stored.public_id,
        key=e.key,
        occurred_at=e.occurred_at,
        recorded_at=stored.recorded_at,
        source=e.source,
        description=e.description,
        reverses=e.reverses,
        reversed_by=stored.reversed_by,
        cycle=stored.cycle_key,
        created_by=stored.created_by,
        postings=[
            PostingView(account=p.account, currency=p.currency, amount=p.amount) for p in e.postings
        ],
    )


def entry_list(entries: Sequence[StoredEntry], total: int) -> EntryListView:
    return EntryListView(total=total, entries=[entry_view(s) for s in entries])


def trial_balance_view(
    totals: Mapping[str, Decimal], balances: Sequence[AccountBalance]
) -> TrialBalanceView:
    return TrialBalanceView(
        balanced=all(v == 0 for v in totals.values()),
        currencies=[
            CurrencyTotal(currency=c, total=v, balanced=v == 0) for c, v in sorted(totals.items())
        ],
        accounts=[account_view(b) for b in balances],
    )


def cycle_view(key: str, description: str, created_at: datetime, result: CycleResult) -> CycleView:
    return CycleView(
        key=key,
        description=description,
        created_at=created_at,
        state=result.state,
        entries=result.entries,
        realised=_amounts(result.realised),
        residual=_amounts(result.residual),
        costs=_amounts(result.costs),
    )


def record_view(r: StoredRecord) -> RecordView:
    warnings = r.details.get("warnings")
    return RecordView(
        id=r.public_id,
        kind=r.kind,
        occurred_at=r.occurred_at,
        has_time=r.has_time,
        account=r.account,
        currency=r.currency,
        amount=r.amount,
        side=r.side,
        status=r.status,
        payment_method=r.payment_method,
        not_posted_reason=r.not_posted_reason,
        entry_key=r.entry_key,
        warnings=[str(w) for w in warnings] if isinstance(warnings, list) else [],
        has_personal_data=r.has_personal_data,
    )


def reconciliation_view(
    report: ReconciliationReport, rules: ReconciliationRules
) -> ReconciliationView:
    return ReconciliationView(
        rules=rules,
        orders=report.orders,
        lines=report.lines,
        matched=len(report.matches),
        open=len(report.open_items),
        explained=len(report.explained),
        unrecorded_matches=report.unrecorded_matches,
        clearing=_amounts(report.clearing),
        matches=[
            MatchItemView(
                order=record_view(m.order),
                line=record_view(m.line),
                delta_seconds=m.delta_seconds,
                matched_at=m.matched_at,
            )
            for m in report.matches
        ],
        open_items=[
            OpenItemView(record=record_view(o.record), kind=o.kind, detail=o.detail)
            for o in report.open_items
        ],
        explanations=[
            ExplanationItemView(
                record=record_view(x.record),
                note=x.note,
                reclass_entry_key=x.reclass_entry_key,
                explained_at=x.explained_at,
                explained_by=x.explained_by,
            )
            for x in report.explained
        ],
    )


def portfolio_view(
    *,
    balances: Sequence[AccountBalance],
    cycles: Iterable[CycleResult],
    snapshots: Iterable[SnapshotRecord],
    fiat: str,
    now: datetime,
    stale_after_seconds: int,
) -> PortfolioView:
    """Holdings of every asset account, valued in ``fiat`` at the conservative bid."""

    snapshot_list = list(snapshots)
    holdings_src = [
        b
        for b in balances
        if b.account.type is AccountType.ASSET and b.account.role is not AccountRole.CLEARING
    ]
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    with ledger_context():
        for b in holdings_src:
            totals[b.account.currency] += b.net
    valuations = {}
    for currency, quantity in sorted(totals.items()):
        if is_fiat_currency(currency):
            continue
        quote = conservative_bid(
            snapshot_list,
            asset=currency,
            fiat=fiat,
            now=now,
            stale_after_seconds=stale_after_seconds,
        )
        valuations[currency] = value_holding(quantity, asset=currency, fiat=fiat, quote=quote)

    values: list[tuple[AccountBalance, Decimal | None, ValuationState]] = []
    for b in holdings_src:
        currency = b.account.currency
        if currency == fiat:
            values.append((b, b.net, ValuationState.VALUED))
            continue
        if is_fiat_currency(currency):
            values.append((b, None, ValuationState.UNKNOWN))
            continue
        valuation = valuations[currency]
        one = value_holding(b.net, asset=currency, fiat=fiat, quote=valuation.quote)
        values.append((b, one.value, one.state))
    complete = all(v is not None for _, v, _ in values)
    with financial_context():
        capital = sum((v for _, v, _ in values if v is not None), Decimal(0))
        holdings = [
            HoldingView(
                account=b.account.code,
                name=b.account.name,
                currency=b.account.currency,
                balance=b.net,
                value=value,
                value_state=state,
                share=(
                    quantize(value / capital, RATIO_STORAGE_SCALE, "ROUND_HALF_EVEN")
                    if complete and value is not None and capital > 0
                    else None
                ),
            )
            for b, value, state in values
        ]
    clearing = {
        b.account.currency: b.net for b in balances if b.account.role is AccountRole.CLEARING
    }
    cycle_list = list(cycles)
    realised: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    with ledger_context():
        for cycle in cycle_list:
            if cycle.state is CycleState.CLOSED:
                for currency, amount in cycle.realised.items():
                    realised[currency] += amount
    costs = {
        b.account.code: b.net
        for b in balances
        if b.account.type is AccountType.EXPENSE and b.net != 0
    }
    cost_totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    expense_currency = {b.account.code: b.account.currency for b in balances}
    with ledger_context():
        for code, amount in costs.items():
            cost_totals[expense_currency[code]] += amount
    quotes = [v.quote for v in valuations.values() if v.quote is not None]
    return PortfolioView(
        as_of=now,
        fiat=fiat,
        valuation_policy=VALUATION_POLICY,
        holdings=holdings,
        valuations=[
            ValuationView(
                asset=v.asset,
                fiat=v.fiat,
                quantity=v.quantity,
                state=v.state,
                value=v.value,
                quote=v.quote,
                exceeds_visible_depth=v.exceeds_visible_depth,
                reason=v.reason,
            )
            for v in valuations.values()
        ],
        capital=capital if complete else None,
        capital_complete=complete,
        clearing=_amounts(clearing),
        realised=_amounts(realised),
        closed_cycles=sum(1 for c in cycle_list if c.state is CycleState.CLOSED),
        open_cycles=sum(1 for c in cycle_list if c.state is CycleState.OPEN),
        costs=_amounts(cost_totals),
        valuation_data_mode=quotes[0].data_mode if quotes else None,
        limitations=list(PORTFOLIO_LIMITATIONS),
    )
