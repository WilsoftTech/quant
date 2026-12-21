"""Operator CLI for tariffs and the settlement profile (docs/decisions/0012).

Reviews are recorded here, not through the HTTP API: the API has no authentication yet, and
approving a tariff decides what the system may call profitable. Uses the same settings as the API
(``DATABASE_URL``). It only writes cost records; it cannot trade, pay or move anything.

Usage (from services/api)::

    uv run python -m scripts.cost_profiles import cost_profiles/tariffs/*.toml --by "Your Name"
    uv run python -m scripts.cost_profiles list
    uv run python -m scripts.cost_profiles show mtn-ug-wallet-send
    uv run python -m scripts.cost_profiles evidence saved-page.html
    uv run python -m scripts.cost_profiles verify mtn-ug-wallet-send --version 1 \\
        --sha256 <first 12+ characters shown by "show"> --reviewer "Your Name" \\
        --effective-from 2026-12-21 --reverify-days 90 --note "Compared with the MTN page"
    uv run python -m scripts.cost_profiles reject mtn-ug-wallet-send --version 1 \\
        --sha256 <...> --reviewer "Your Name" --note "Superseded tariff guide"

``reject`` also revokes an earlier verification.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime, timedelta
from glob import glob
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.database.session import Database
from app.domain.costs import (
    CostBook,
    ProfileVersion,
    Review,
    ReviewDecision,
    Tariff,
    TariffVersion,
)
from app.services.costs.evidence import evidence_sha256
from app.services.costs.files import CostFileError, load_cost_file
from app.services.costs.repository import CostRepository, CostStoreError

MIN_HASH_PREFIX = 12


def _versions(book: CostBook, key: str) -> tuple[TariffVersion, ...] | tuple[ProfileVersion, ...]:
    if key in book.tariffs:
        return book.tariffs[key]
    found = tuple(p for p in book.profiles if p.content.key == key)
    if not found:
        raise CostStoreError(f"nothing is stored as {key!r}")
    return found


def import_files(repository: CostRepository, patterns: list[str], by: str, now: datetime) -> None:
    # Windows shells do not expand wildcards.
    paths = [path for pattern in patterns for path in (sorted(glob(pattern)) or [pattern])]
    files = [load_cost_file(path) for path in paths]  # validate everything before writing
    for file in files:
        results = [repository.add_tariff(t, created_by=by, now=now) for t in file.tariffs]
        if file.settlement_profile is not None:
            results.append(repository.add_profile(file.settlement_profile, created_by=by, now=now))
        for r in results:
            state = "stored, PENDING_VERIFICATION" if r.created else "unchanged"
            print(f"{r.key} v{r.version} {r.content_sha256[:12]} {state}")


def list_all(book: CostBook, today: date) -> None:
    if not book.tariffs and not book.profiles:
        print("Nothing stored. Run: import cost_profiles/tariffs/*.toml --by <name>")
    for key, versions in book.tariffs.items():
        latest = versions[-1]
        gaps = "; ".join(latest.content.verification_gaps())
        print(
            f"{latest.status(today).value:22} {key} v{latest.version}{f'  [{gaps}]' * bool(gaps)}"
        )
    for profile in book.profiles[-1:]:
        print(
            f"{profile.status(today).value:22} {profile.content.key} v{profile.version} (profile)"
        )


def show(book: CostBook, key: str, today: date) -> None:
    for item in _versions(book, key):
        print(
            f"--- {key} v{item.version}  {item.status(today).value}  sha256 {item.content_sha256}"
        )
        print(item.content.model_dump_json(indent=2))
        if isinstance(item.content, Tariff):
            for gap in item.content.verification_gaps():
                print(f"cannot be verified: {gap}")
        for review in item.reviews:
            print(
                f"{review.reviewed_at:%Y-%m-%d} {review.decision} {review.reviewer}: {review.note}"
            )


def review(repository: CostRepository, args: argparse.Namespace, now: datetime) -> None:
    versions = _versions(repository.load(now), args.key)
    item = next((v for v in versions if v.version == args.version), None)
    if item is None:
        raise CostStoreError(f"{args.key} has no version {args.version}")
    prefix = args.sha256.lower()
    if len(prefix) < MIN_HASH_PREFIX or not item.content_sha256.startswith(prefix):
        raise CostStoreError(
            f"--sha256 must repeat at least {MIN_HASH_PREFIX} characters of the content hash you "
            "reviewed; it does not match what is stored"
        )
    verify = args.command == "verify"
    zone = ZoneInfo(get_settings().app_timezone)
    decision = Review(
        decision=ReviewDecision.VERIFIED if verify else ReviewDecision.REJECTED,
        reviewer=args.reviewer,
        reviewed_at=now,
        content_sha256=item.content_sha256,
        note=args.note,
        effective_from=args.effective_from if verify else None,
        reverify_by=(
            now.astimezone(zone).date() + timedelta(days=args.reverify_days) if verify else None
        ),
        evidence_sha256=(
            evidence_sha256(args.evidence_file) if verify and args.evidence_file else None
        ),
    )
    repository.add_review(args.key, args.version, decision)
    print(f"{args.key} v{args.version}: {decision.decision.value} by {decision.reviewer}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("import", help="store files as new, unreviewed versions")
    add.add_argument("files", nargs="+")
    add.add_argument("--by", required=True, help="who imports them")
    commands.add_parser("list", help="latest version and status of everything")
    commands.add_parser("show", help="full content, hash and reviews").add_argument("key")
    commands.add_parser("evidence", help="hash of a saved evidence file").add_argument("file")
    for name in ("verify", "reject"):
        command = commands.add_parser(name)
        command.add_argument("key")
        command.add_argument("--version", type=int, required=True)
        command.add_argument("--sha256", required=True, help="content hash you reviewed")
        command.add_argument("--reviewer", required=True)
        command.add_argument("--note", required=True, help="what you checked")
        if name == "verify":
            command.add_argument("--effective-from", type=date.fromisoformat, required=True)
            command.add_argument(
                "--reverify-days", type=int, choices=range(1, 181), metavar="1-180", required=True
            )
            command.add_argument("--evidence-file", help="page, PDF or screenshot you reviewed")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "evidence":
        print(evidence_sha256(args.file))
        return 0
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    url = settings.database_url.get_secret_value()
    now = datetime.now(UTC)
    today = now.astimezone(ZoneInfo(settings.app_timezone)).date()
    parsed = make_url(url)
    print(f"database: {parsed.database} on {parsed.host}")
    db = Database(url, connect_timeout_seconds=settings.database_connect_timeout_seconds)
    repository = CostRepository(db)
    try:
        if args.command == "import":
            import_files(repository, args.files, args.by, now)
        elif args.command == "list":
            list_all(repository.load(now), today)
        elif args.command == "show":
            show(repository.load(now), args.key, today)
        else:
            review(repository, args, now)
    except SQLAlchemyError as exc:
        print(f"database error: {type(exc).__name__}", file=sys.stderr)
        return 1
    except (CostFileError, CostStoreError, ValueError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
