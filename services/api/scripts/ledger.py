"""Operator CLI for the ledger, statements, Binance order history and reconciliation (Phase 07).

The API is read only. Every write to the books comes from this CLI: accounts, manual and opening
entries, reversals, statement imports, Binance order sync, reconciliation matches, explanations and
trade cycles. Nothing here moves money: the only outbound requests are two signed, read-only
Binance GETs (docs/decisions/0018), sent after the key has been checked to be read-only.

Usage (from services/api)::

    uv run python -m scripts.ledger key generate
    uv run python -m scripts.ledger accounts import ledger/ledger.example.toml --by "Your Name"
    uv run python -m scripts.ledger accounts list
    uv run python -m scripts.ledger entries post ledger/opening.example.toml --by "Your Name"
    uv run python -m scripts.ledger entries list --limit 20
    uv run python -m scripts.ledger entries reverse <entry key> --reason "typo" --by "Your Name"
    uv run python -m scripts.ledger statement import export.csv --source mtn-momo \\
        --config ledger/ledger.example.toml --by "Your Name"
    uv run python -m scripts.ledger binance check-key
    uv run python -m scripts.ledger binance sync --days 30 --by "Your Name"
    uv run python -m scripts.ledger reconcile --config ledger/ledger.example.toml --by "Your Name"
    uv run python -m scripts.ledger report --config ledger/ledger.example.toml
    uv run python -m scripts.ledger explain <record id> --note "Own deposit" --by "Your Name" \\
        [--reclassify-to equity:owner:ugx]
    uv run python -m scripts.ledger record show <record id>
    uv run python -m scripts.ledger cycle create 2026-12-25-a --entry binance:order:1 \\
        --entry binance:order:2 --description "MTN buy, Airtel sell" --by "Your Name"
    uv run python -m scripts.ledger cycles
    uv run python -m scripts.ledger trial-balance
    uv run python -m scripts.ledger purge-personal
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.protection import FieldProtectionError, FieldProtector, generate_key
from app.database.session import Database
from app.domain.ledger import normal_balance
from app.domain.reconciliation import ReconciliationRules
from app.providers.account_history import AccountHistoryProvider
from app.providers.binance_account.client import BinanceSignedClient
from app.providers.binance_account.provider import BinanceAccountHistory, HistoryRangeError
from app.providers.errors import ProviderError
from app.services.ledger.files import (
    LedgerFileError,
    load_entry_file,
    load_ledger_config,
    load_statement,
)
from app.services.ledger.repository import LedgerRepository, LedgerStoreError
from app.services.ledger.sync import UnsafeKeyError, check_key, sync_orders

MAX_SYNC_DAYS = 180


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("give a time zone, e.g. 2026-12-24T00:00:00+03:00")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scripts.ledger", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    key = sub.add_parser("key", help="encryption keys").add_subparsers(dest="action", required=True)
    key.add_parser("generate", help="print a new key for LEDGER_ENCRYPTION_KEYS")

    accounts = sub.add_parser("accounts").add_subparsers(dest="action", required=True)
    imp = accounts.add_parser("import", help="store the [[account]] tables of a ledger file")
    imp.add_argument("file")
    imp.add_argument("--by", required=True)
    accounts.add_parser("list", help="accounts and balances")

    entries = sub.add_parser("entries").add_subparsers(dest="action", required=True)
    post = entries.add_parser("post", help="post the [[entry]] tables of a file")
    post.add_argument("file")
    post.add_argument("--by", required=True)
    lst = entries.add_parser("list")
    lst.add_argument("--account")
    lst.add_argument("--limit", type=int, default=50)
    rev = entries.add_parser("reverse", help="post the reversal of an entry")
    rev.add_argument("key")
    rev.add_argument("--reason", required=True)
    rev.add_argument("--by", required=True)

    statement = sub.add_parser("statement").add_subparsers(dest="action", required=True)
    simp = statement.add_parser("import", help="import a CSV statement export")
    simp.add_argument("file")
    simp.add_argument("--source", required=True, help="a [[statement_source]] key")
    simp.add_argument("--config", required=True)
    simp.add_argument("--by", required=True)

    binance = sub.add_parser("binance").add_subparsers(dest="action", required=True)
    binance.add_parser("check-key", help="verify the key is read-only and IP-restricted")
    sync = binance.add_parser("sync", help="fetch completed P2P orders into the ledger")
    span = sync.add_mutually_exclusive_group(required=True)
    span.add_argument("--days", type=int)
    span.add_argument("--from", dest="start", type=_instant)
    sync.add_argument("--to", dest="end", type=_instant)
    sync.add_argument("--by", required=True)

    rec = sub.add_parser("reconcile", help="match orders against statement lines")
    rec.add_argument("--config")
    rec.add_argument("--by", required=True)
    report = sub.add_parser("report", help="matches, open exceptions and explanations")
    report.add_argument("--config")

    explain = sub.add_parser("explain", help="close an exception with a note")
    explain.add_argument("record")
    explain.add_argument("--note", required=True)
    explain.add_argument("--reclassify-to")
    explain.add_argument("--by", required=True)

    record = sub.add_parser("record").add_subparsers(dest="action", required=True)
    show = record.add_parser("show", help="a source record, with its decrypted personal fields")
    show.add_argument("id")

    cycle = sub.add_parser("cycle").add_subparsers(dest="action", required=True)
    create = cycle.add_parser("create", help="group entries into a trade cycle")
    create.add_argument("key")
    create.add_argument("--entry", action="append", required=True)
    create.add_argument("--description", required=True)
    create.add_argument("--by", required=True)
    sub.add_parser("cycles", help="trade cycles and their realised result")
    sub.add_parser("trial-balance", help="sum of postings per currency (always zero)")
    sub.add_parser("purge-personal", help="delete personal fields past their retention")
    return parser


def _rules(config: str | None, settings: Settings) -> ReconciliationRules:
    if config is None:
        return ReconciliationRules(timezone=settings.app_timezone)
    return load_ledger_config(config).reconciliation


def _protector(settings: Settings) -> FieldProtector | None:
    keys = settings.ledger_encryption_keys
    return FieldProtector(keys.get_secret_value()) if keys is not None else None


def _binance(settings: Settings) -> AccountHistoryProvider:
    if not settings.binance_account_history_enabled:
        raise LedgerStoreError("set BINANCE_ACCOUNT_HISTORY_ENABLED=true (read-only key needed)")
    key, secret = settings.binance_api_key, settings.binance_api_secret
    assert key is not None
    assert secret is not None
    client = BinanceSignedClient(
        base_url=settings.binance_sapi_base_url,
        api_key=key,
        api_secret=secret,
        timeout_seconds=settings.provider_request_timeout_seconds,
        recv_window_ms=settings.binance_recv_window_ms,
    )
    return BinanceAccountHistory(client)


async def _with_provider(
    settings: Settings, args: argparse.Namespace, repo: LedgerRepository
) -> int:
    provider = _binance(settings)
    try:
        if args.action == "check-key":
            permissions = await check_key(provider)
            enabled = sorted(name for name, on in permissions.flags.items() if on)
            print(f"key is read-only and IP-restricted; enabled: {', '.join(enabled)}")
            return 0
        now = datetime.now(UTC)
        end = args.end or now
        start = args.start or end - timedelta(days=args.days)
        if args.days is not None and not 1 <= args.days <= MAX_SYNC_DAYS:
            raise HistoryRangeError(f"--days must be between 1 and {MAX_SYNC_DAYS}")
        result = await sync_orders(provider, repo, start=start, end=end, by=args.by, now=now)
        print(
            f"orders: {result.created} new, {result.unchanged} already stored, "
            f"{result.pending} not final (fetched again later), {result.not_posted} not posted"
        )
        for number in result.conflicts:
            print(f"conflict: order {number} differs from the stored copy (not overwritten)")
        return 1 if result.conflicts else 0
    finally:
        await provider.aclose()


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == "key":
        print(generate_key())
        return 0
    if settings.database_url is None:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    url = settings.database_url.get_secret_value()
    print(f"database: {make_url(url).database}", file=sys.stderr)
    db = Database(url, connect_timeout_seconds=settings.database_connect_timeout_seconds)
    repo = LedgerRepository(db, _protector(settings))
    now = datetime.now(UTC)
    try:
        match args.command, getattr(args, "action", None):
            case "accounts", "import":
                created, unchanged = repo.import_chart(
                    load_ledger_config(args.file).chart(), by=args.by, now=now
                )
                print(f"accounts: {created} new, {unchanged} unchanged")
            case "accounts", "list":
                for b in repo.balances():
                    a = b.account
                    print(
                        f"{a.code:36} {a.type:9} {a.role:12} "
                        f"{normal_balance(a, b.net):>24f} {a.currency}"
                    )
            case "entries", "post":
                results = repo.post(load_entry_file(args.file).entry, by=args.by, now=now)
                for posted in results:
                    print(f"{posted.key}: {'posted' if posted.created else 'already posted'}")
            case "entries", "list":
                for s in repo.entries(limit=args.limit, account=args.account):
                    e = s.entry
                    print(f"{e.occurred_at:%Y-%m-%d %H:%M} {e.source:16} {e.key}  {e.description}")
                    for p in e.postings:
                        print(f"    {p.account:36} {p.amount:>24f} {p.currency}")
            case "entries", "reverse":
                reversed_entry = repo.reverse(args.key, reason=args.reason, by=args.by, now=now)
                print(f"{reversed_entry.key}: posted")
            case "statement", "import":
                source = load_ledger_config(args.config).source(args.source)
                parsed = load_statement(args.file, source)
                outcome = repo.import_statement(source, parsed, by=args.by, now=now)
                if outcome.already_imported:
                    print(f"this file was imported before ({outcome.public_id}); nothing changed")
                else:
                    print(
                        f"import {outcome.public_id}: {outcome.rows} rows, {outcome.created} new, "
                        f"{outcome.duplicates} already stored, "
                        f"{outcome.skipped_by_status} skipped by status"
                    )
            case "binance", _:
                return asyncio.run(_with_provider(settings, args, repo))
            case "reconcile", _:
                rec = repo.reconcile(_rules(args.config, settings), by=args.by, now=now)
                print(f"new matches: {rec.new_matches}; open exceptions: {rec.open_items}")
            case "report", _:
                rules = _rules(args.config, settings)
                report = repo.report(rules)
                print(
                    f"orders {report.orders}, lines {report.lines}, matched {len(report.matches)},"
                    f" open {len(report.open_items)}, explained {len(report.explained)}"
                )
                if report.unrecorded_matches:
                    print(f"{report.unrecorded_matches} match(es) found: run reconcile to store")
                for currency, amount in sorted(report.clearing.items()):
                    print(f"clearing {currency}: {amount:f}")
                for item in report.open_items:
                    r = item.record
                    print(
                        f"OPEN {item.kind:30} {r.public_id} {r.occurred_at:%Y-%m-%d %H:%M} "
                        f"{r.amount:f} {r.currency} {item.detail or ''}"
                    )
            case "explain", _:
                key = repo.explain(
                    args.record,
                    note=args.note,
                    by=args.by,
                    now=now,
                    reclassify_to=args.reclassify_to,
                )
                print("explained" + (f"; reclassified by {key}" if key else ""))
            case "record", "show":
                found = next((r for r in repo.source_records() if r.public_id == args.id), None)
                if found is None:
                    print(f"no record {args.id}", file=sys.stderr)
                    return 1
                print(
                    f"{found.kind} {found.key} {found.occurred_at:%Y-%m-%d %H:%M} "
                    f"{found.amount:f} {found.currency} entry {found.entry_key or '-'}"
                )
                if found.has_personal_data:
                    memo, counterparty = repo.personal_fields(found.public_id)
                    print(f"memo: {memo or '-'}\ncounterparty: {counterparty or '-'}")
            case "cycle", "create":
                count = repo.create_cycle(
                    args.key,
                    description=args.description,
                    entry_keys=args.entry,
                    by=args.by,
                    now=now,
                )
                print(f"cycle {args.key}: {count} entries")
            case "cycles", _:
                for key, _description, _at, result in repo.cycles():
                    realised = ", ".join(f"{v:f} {c}" for c, v in result.realised.items()) or "-"
                    residual = ", ".join(f"{v:f} {c}" for c, v in result.residual.items()) or "-"
                    print(f"{key:30} {result.state:6} realised {realised}; residual {residual}")
            case "trial-balance", _:
                totals = repo.trial_balance()
                for currency, total in sorted(totals.items()):
                    print(f"{currency}: {total:f}")
                if any(v != 0 for v in totals.values()):
                    print("NOT BALANCED", file=sys.stderr)
                    return 1
            case "purge-personal", _:
                cutoff = now - timedelta(days=settings.ledger_personal_data_retention_days)
                print(f"personal fields deleted: {repo.purge_personal(cutoff)}")
            case _:  # pragma: no cover - argparse requires a known command
                return 2
    except (
        LedgerFileError,
        LedgerStoreError,
        FieldProtectionError,
        HistoryRangeError,
        UnsafeKeyError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ProviderError as exc:
        print(f"error: {exc.public_message} ({exc.code})", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(f"database error: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        db.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(args, get_settings())


if __name__ == "__main__":
    sys.exit(main())
