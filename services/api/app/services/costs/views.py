"""Read models for the cost-profile endpoints."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.domain.costs import CostProblem, ProfileVersion, TariffVersion
from app.domain.currency import get_fiat_currency
from app.domain.market import TradingPair
from app.domain.opportunity import P2P_ASSET_SCALE
from app.domain.precision import SettlementSide, financial_context, round_fiat
from app.domain.profitability import (
    CycleFacts,
    P2PRole,
    ResolvedCosts,
    cost_blockers,
    price_tariff,
    simulate_costs,
    tariff_blocker,
)
from app.domain.provider import DataMode, FreshnessState
from app.schemas.costs import (
    CostProfileOverview,
    CostSimulationView,
    RailPairReadiness,
    SettlementProfileView,
    TariffDetail,
    TariffVersionView,
    TariffView,
)


def _version_view(item: TariffVersion, today: date) -> TariffVersionView:
    t = item.content
    return TariffVersionView(
        version=item.version,
        status=item.status(today),
        content_sha256=item.content_sha256,
        created_at=item.created_at,
        description=t.description,
        amount_currency=t.amount_currency,
        fee_currency=t.fee_currency,
        deduction=t.deduction,
        tax_inclusive=t.tax_inclusive,
        brackets=list(t.brackets),
        zero_evidence=t.zero_evidence,
        published_effective_from=t.effective_from,
        published_effective_to=t.effective_to,
        source=t.source,
        open_questions=list(t.open_questions),
        verification_gaps=t.verification_gaps(),
        reviews=list(reversed(item.reviews)),
    )


def tariff_view(costs: ResolvedCosts, versions: tuple[TariffVersion, ...]) -> TariffView:
    latest = versions[-1]
    applied = costs.tariff(latest.content.key)
    return TariffView(
        key=latest.content.key,
        provider=latest.content.provider,
        service=latest.content.service,
        payment_method_id=latest.content.payment_method_id,
        usable=not isinstance(applied, CostProblem),
        problem=tariff_blocker(costs, latest.content.key),
        applied_version=None if isinstance(applied, CostProblem) else applied.version,
        latest=_version_view(latest, costs.today),
        versions=len(versions),
    )


def tariff_detail(costs: ResolvedCosts, versions: tuple[TariffVersion, ...]) -> TariffDetail:
    return TariffDetail(
        **{name: getattr(tariff_view(costs, versions), name) for name in TariffView.model_fields},
        history=[_version_view(v, costs.today) for v in reversed(versions)],
    )


def _profile_view(item: ProfileVersion, today: date) -> SettlementProfileView:
    return SettlementProfileView(
        version=item.version,
        status=item.status(today),
        content_sha256=item.content_sha256,
        created_at=item.created_at,
        profile=item.content,
        reviews=list(reversed(item.reviews)),
    )


def cost_profile_overview(
    costs: ResolvedCosts, *, pair: TradingPair, rails: tuple[str, ...], storage_configured: bool
) -> CostProfileOverview:
    book = costs.book
    readiness = []
    for buy_rail in rails:
        for sell_rail in rails:
            blockers = cost_blockers(costs, buy_rail, sell_rail, asset=pair.asset, fiat=pair.fiat)
            readiness.append(
                RailPairReadiness(
                    buy_rail=buy_rail, sell_rail=sell_rail, ready=not blockers, blockers=blockers
                )
            )
    return CostProfileOverview(
        pair=pair,
        checked_on=costs.today,
        storage_configured=storage_configured,
        tariffs=[tariff_view(costs, v) for v in book.tariffs.values()] if book else [],
        settlement_profile=(
            _profile_view(book.profiles[-1], costs.today) if book and book.profiles else None
        ),
        profile_problem=costs.profile_blocker(),
        readiness=readiness,
    )


def cost_simulation(
    costs: ResolvedCosts,
    *,
    pair: TradingPair,
    buy_rail: str,
    sell_rail: str,
    quantity: Decimal,
    buy_price: Decimal,
    sell_price: Decimal,
    roles: tuple[P2PRole, P2PRole],
) -> CostSimulationView:
    minor = get_fiat_currency(pair.fiat).minor_units
    facts = CycleFacts(
        # Hypothetical input, labelled as such: these facts could never pass the gate.
        data_mode=DataMode.MOCK,
        freshness=FreshnessState.MOCK,
        asset=pair.asset,
        fiat=pair.fiat,
        fiat_minor_units=minor,
        asset_scale=P2P_ASSET_SCALE,
        buy_rail=buy_rail,
        sell_rail=sell_rail,
        buy_price=buy_price,
        sell_price=sell_price,
        quantity=quantity,
        buy_available=quantity,
        sell_available=quantity,
        sell_minimum=Decimal(0),
        limits_verified=False,
        counterparty_orders=(None, None),
    )
    with financial_context():
        paid = round_fiat(quantity * buy_price, minor, SettlementSide.PAY)
    return CostSimulationView(
        pair=pair,
        buy_rail=buy_rail,
        sell_rail=sell_rail,
        buy_role=roles[0],
        sell_role=roles[1],
        quantity=quantity,
        buy_price=buy_price,
        sell_price=sell_price,
        fiat_paid=paid,
        route=simulate_costs(facts, costs, roles=roles),
        tariffs=[
            price_tariff(costs, v[-1], quantity=quantity, fiat_amount=paid, fiat_minor_units=minor)
            for v in (costs.book.tariffs.values() if costs.book else ())
        ],
    )
