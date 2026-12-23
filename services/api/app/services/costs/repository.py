"""Storage for tariffs, settlement profiles and reviews (synchronous; run in a worker thread).

Append-only: this module only ever inserts, and database triggers reject anything else. Every
read rebuilds the domain objects, which recompute their content hash. A row that was altered
behind the application's back therefore fails to load, and without costs there is no net figure.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from app.database.models import (
    CostReviewRecord,
    SettlementProfileRecord,
    TariffBracketRecord,
    TariffVersionRecord,
)
from app.database.session import Database
from app.domain.costs import (
    CostBook,
    P2PTariffs,
    ProfileVersion,
    Review,
    SettlementProfile,
    Tariff,
    TariffVersion,
    content_hash,
    review_problems,
)

#: Transaction-scoped advisory lock taken by every import. The key checks of a tariff and of the
#: profile read two tables, so only a shared lock stops two imports passing them at once.
_IMPORT_LOCK: Final = 0x57514330  # "WQC0"


def _lock_imports(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _IMPORT_LOCK})


class CostStoreError(ValueError):
    """The requested change is not allowed. The message is safe to show the operator."""


@dataclass(frozen=True, slots=True)
class ImportResult:
    key: str
    version: int
    content_sha256: str
    created: bool


def _review(row: CostReviewRecord) -> dict[str, object]:
    names = (
        "decision", "reviewer", "reviewed_at", "content_sha256", "note", "effective_from",
        "reverify_by", "evidence_sha256",
    )  # fmt: skip
    return {name: getattr(row, name) for name in names}


def _tariff_version(row: TariffVersionRecord) -> TariffVersion:
    bracket_fields = ("min_amount", "max_amount", "fixed", "ratio", "minimum", "maximum")
    return TariffVersion.model_validate(
        {
            "version": row.version,
            "content_sha256": row.content_sha256,
            "created_at": row.created_at,
            "reviews": tuple(_review(r) for r in row.reviews),
            "content": {
                "key": row.tariff_key,
                "provider": row.provider,
                "service": row.service,
                "payment_method_id": row.payment_method_id,
                "description": row.description,
                "amount_currency": row.amount_currency,
                "fee_currency": row.fee_currency,
                "deduction": row.deduction,
                "tax_inclusive": row.tax_inclusive,
                "brackets": tuple(
                    {name: getattr(b, name) for name in bracket_fields} for b in row.brackets
                ),
                "zero_evidence": row.zero_evidence,
                "effective_from": row.effective_from,
                "effective_to": row.effective_to,
                "source": {
                    "url": row.source_url,
                    "title": row.source_title,
                    "retrieved_at": row.source_retrieved_at,
                    "published_on": row.source_published_on,
                    "sha256": row.source_sha256,
                    "excerpt": row.source_excerpt,
                },
                "open_questions": tuple(row.open_questions),
            },
        }
    )


def _profile_version(row: SettlementProfileRecord) -> ProfileVersion:
    return ProfileVersion.model_validate(
        {
            "version": row.version,
            "content_sha256": row.content_sha256,
            "created_at": row.created_at,
            "reviews": tuple(_review(r) for r in row.reviews),
            "content": {
                "key": row.profile_key,
                "description": row.description,
                "asset": row.asset_code,
                "fiat": row.fiat_code,
                "p2p": P2PTariffs.model_validate(row.p2p_tariffs),
                "routes": tuple(row.routes),
                "capital_ceiling": row.capital_ceiling,
                "max_ad_share": row.max_ad_share,
                "min_counterparty_orders": row.min_counterparty_orders,
                "accept_unverified_ad_limits": row.accept_unverified_ad_limits,
                "buffers": {
                    "slippage_ratio": row.slippage_ratio,
                    "risk_ratio": row.risk_ratio,
                    "fixed": row.fixed_buffer,
                },
            },
        }
    )


class CostRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- read --------------------------------------------------------------------------
    @staticmethod
    def _tariff_rows(session: Session, key: str | None = None) -> list[TariffVersionRecord]:
        statement = (
            select(TariffVersionRecord)
            .options(
                selectinload(TariffVersionRecord.brackets),
                selectinload(TariffVersionRecord.reviews),
            )
            .order_by(TariffVersionRecord.tariff_key, TariffVersionRecord.version)
        )
        if key is not None:
            statement = statement.where(TariffVersionRecord.tariff_key == key)
        return list(session.execute(statement).scalars())

    @staticmethod
    def _profile_rows(session: Session) -> list[SettlementProfileRecord]:
        statement = (
            select(SettlementProfileRecord)
            .options(selectinload(SettlementProfileRecord.reviews))
            .order_by(SettlementProfileRecord.version)
        )
        return list(session.execute(statement).scalars())

    # Tariffs and the profile share one namespace: the CLI and ``add_review`` look a key up as a
    # tariff first, so a profile named like a tariff could never be reviewed, and append-only
    # storage leaves no way to rename it.
    @staticmethod
    def _tariff_key_taken(session: Session, key: str) -> bool:
        statement = select(TariffVersionRecord.id).where(TariffVersionRecord.tariff_key == key)
        return session.execute(statement.limit(1)).first() is not None

    @staticmethod
    def _profile_key_taken(session: Session, key: str) -> bool:
        statement = select(SettlementProfileRecord.id).where(
            SettlementProfileRecord.profile_key == key
        )
        return session.execute(statement.limit(1)).first() is not None

    def load(self, now: datetime) -> CostBook:
        with self._db.transaction() as session:
            tariffs: dict[str, list[TariffVersion]] = defaultdict(list)
            for row in self._tariff_rows(session):
                tariffs[row.tariff_key].append(_tariff_version(row))
            profiles = tuple(_profile_version(row) for row in self._profile_rows(session))
        return CostBook(
            tariffs={key: tuple(items) for key, items in tariffs.items()},
            profiles=profiles,
            loaded_at=now,
        )

    # --- import (always unreviewed) ----------------------------------------------------
    def add_tariff(self, tariff: Tariff, *, created_by: str, now: datetime) -> ImportResult:
        """Store ``tariff`` as a new, unreviewed version unless it equals the latest one."""

        digest = content_hash(tariff)
        with self._db.transaction() as session:
            _lock_imports(session)  # held until commit
            if self._profile_key_taken(session, tariff.key):
                raise CostStoreError(
                    f"{tariff.key!r} is already the settlement profile's key; "
                    "give the tariff another key"
                )
            rows = self._tariff_rows(session, tariff.key)
            if rows and rows[-1].content_sha256 == digest:
                return ImportResult(tariff.key, rows[-1].version, digest, created=False)
            source = tariff.source
            row = TariffVersionRecord(
                tariff_key=tariff.key,
                version=rows[-1].version + 1 if rows else 1,
                provider=tariff.provider,
                service=tariff.service.value,
                payment_method_id=tariff.payment_method_id,
                description=tariff.description,
                amount_currency=tariff.amount_currency,
                fee_currency=tariff.fee_currency,
                deduction=tariff.deduction.value if tariff.deduction else None,
                tax_inclusive=tariff.tax_inclusive,
                zero_evidence=tariff.zero_evidence,
                effective_from=tariff.effective_from,
                effective_to=tariff.effective_to,
                source_url=source.url,
                source_title=source.title,
                source_retrieved_at=source.retrieved_at,
                source_published_on=source.published_on,
                source_sha256=source.sha256,
                source_excerpt=source.excerpt,
                open_questions=list(tariff.open_questions),
                content_sha256=digest,
                created_at=now,
                created_by=created_by,
                brackets=[
                    TariffBracketRecord(position=i, **bracket.model_dump())
                    for i, bracket in enumerate(tariff.brackets)
                ],
            )
            session.add(row)
            session.flush()
            session.expire_all()
            # Read back before committing: a value the columns cannot hold exactly would change
            # the hash, and the transaction rolls back instead of storing a rounded tariff.
            _tariff_version(self._tariff_rows(session, tariff.key)[-1])
            return ImportResult(tariff.key, row.version, digest, created=True)

    def add_profile(
        self, profile: SettlementProfile, *, created_by: str, now: datetime
    ) -> ImportResult:
        digest = content_hash(profile)
        with self._db.transaction() as session:
            _lock_imports(session)  # held until commit
            rows = self._profile_rows(session)
            if rows and rows[-1].profile_key != profile.key:
                raise CostStoreError(
                    f"the settlement profile is called {rows[-1].profile_key!r}; "
                    "import a new version of it"
                )
            if self._tariff_key_taken(session, profile.key):
                raise CostStoreError(
                    f"{profile.key!r} is already a tariff's key; give the profile another key"
                )
            if rows and rows[-1].content_sha256 == digest:
                return ImportResult(profile.key, rows[-1].version, digest, created=False)
            row = SettlementProfileRecord(
                profile_key=profile.key,
                version=rows[-1].version + 1 if rows else 1,
                description=profile.description,
                asset_code=profile.asset,
                fiat_code=profile.fiat,
                p2p_tariffs=profile.p2p.model_dump(mode="json"),
                routes=[route.model_dump(mode="json") for route in profile.routes],
                capital_ceiling=profile.capital_ceiling,
                max_ad_share=profile.max_ad_share,
                min_counterparty_orders=profile.min_counterparty_orders,
                accept_unverified_ad_limits=profile.accept_unverified_ad_limits,
                slippage_ratio=profile.buffers.slippage_ratio,
                risk_ratio=profile.buffers.risk_ratio,
                fixed_buffer=profile.buffers.fixed,
                content_sha256=digest,
                created_at=now,
                created_by=created_by,
            )
            session.add(row)
            session.flush()
            session.expire_all()
            _profile_version(self._profile_rows(session)[-1])
            return ImportResult(profile.key, row.version, digest, created=True)

    # --- review ------------------------------------------------------------------------
    def add_review(self, key: str, version: int, review: Review) -> None:
        """Record a decision about one tariff or settlement-profile version."""

        with self._db.transaction() as session:
            record = CostReviewRecord(**review.model_dump(mode="python"))
            record.decision = review.decision.value
            tariffs = self._tariff_rows(session, key)
            profiles = [p for p in self._profile_rows(session) if p.profile_key == key]
            item: TariffVersion | ProfileVersion
            if tariffs:
                tariff_row = next((r for r in tariffs if r.version == version), None)
                if tariff_row is None:
                    raise CostStoreError(f"{key} has no version {version}")
                item, latest = _tariff_version(tariff_row), tariffs[-1].version
                record.tariff_version_id = tariff_row.id
            else:
                profile_row = next((r for r in profiles if r.version == version), None)
                if profile_row is None:
                    raise CostStoreError(f"nothing is stored as {key} version {version}")
                item, latest = _profile_version(profile_row), profiles[-1].version
                record.settlement_profile_id = profile_row.id
            problems = review_problems(item, review, latest_version=latest)
            if problems:
                raise CostStoreError("; ".join(problems))
            session.add(record)
