"""Operator CLI for strategies and backtests (Phase 06, docs/decisions/0017).

Everything this CLI produces is simulated and labelled PAPER. It reads stored snapshots and
verified costs, and writes only strategies, runs and paper trades: it cannot trade, pay or move
anything, and it never calls a market-data provider. Uses the API's settings (``DATABASE_URL``).

Usage (from services/api)::

    uv run python -m scripts.simulation strategy import strategies/example.toml --by "Your Name"
    uv run python -m scripts.simulation strategy list
    uv run python -m scripts.simulation strategy show mtn-same-rail
    uv run python -m scripts.simulation backtest mtn-same-rail --days 7 --seed 1 --by "Your Name"
    uv run python -m scripts.simulation backtest mtn-same-rail --from 2026-12-18T00:00:00+03:00 \\
        --to 2026-12-24T00:00:00+03:00 --assumptions strategies/assumptions.toml --by "Your Name"
    uv run python -m scripts.simulation runs
    uv run python -m scripts.simulation show <run id>
    uv run python -m scripts.simulation verify <run id>

``verify`` replays a stored backtest from its recorded inputs and seed and reports whether the
inputs and every trade are reproduced bit for bit.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.database.session import Database
from app.domain.performance import Metrics
from app.domain.strategy import ExecutionAssumptions
from app.services.costs.repository import CostRepository, CostStoreError
from app.services.simulation.backtest import (
    BacktestRequest,
    run_and_store,
    run_limitations,
    verify,
)
from app.services.simulation.files import (
    SimulationFileError,
    load_assumptions,
    load_simulation_file,
)
from app.services.simulation.repository import SimulationRepository, SimulationStoreError

MAX_DAYS = 31


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("give a time zone, e.g. 2026-12-24T00:00:00+03:00")
    return parsed


def print_metrics(m: Metrics, fiat: str) -> None:
    def ratio(value: object) -> str:
        return "n/a" if value is None else f"{value:f}"

    print(f"window          {m.window_start:%Y-%m-%d %H:%M} .. {m.window_end:%Y-%m-%d %H:%M} UTC")
    print(f"cycles          {m.trades} ({', '.join(f'{k} {v}' for k, v in m.outcomes.items())})")
    if m.miss_reasons:
        print(f"missed because  {', '.join(f'{k} {v}' for k, v in m.miss_reasons.items())}")
    print(f"filled          {m.filled} (partial {m.partial_fills}, profitable {m.profitable})")
    print(f"net P&L (PAPER) {m.net_profit:f} {fiat}")
    print(f"  gross         {m.gross_profit:f}")
    print(f"  costs         {m.total_costs:f}  buffers {m.total_buffers:f}")
    print(f"  friction      {m.total_friction:f}")
    print(f"return on cap.  {ratio(m.return_on_capital)}")
    print(f"hit rate        {ratio(m.hit_rate)}")
    print(f"average / worst {ratio(m.average_net)} / {ratio(m.worst_net)}")
    print(f"max drawdown    {m.max_drawdown:f} ({ratio(m.max_drawdown_ratio)} of capital)")
    print(f"utilisation     {ratio(m.capital_utilisation)}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    strategy = commands.add_parser("strategy", help="import, list or show strategies")
    actions = strategy.add_subparsers(dest="action", required=True)
    add = actions.add_parser("import", help="store a [strategy] file as its next version")
    add.add_argument("file")
    add.add_argument("--by", required=True, help="who imports it")
    actions.add_parser("list", help="every stored version")
    show = actions.add_parser("show", help="one version in full")
    show.add_argument("key")
    show.add_argument("--version", type=int)

    backtest = commands.add_parser("backtest", help="replay stored snapshots and store the run")
    backtest.add_argument("key")
    backtest.add_argument("--version", type=int, help="default: the latest")
    backtest.add_argument("--from", dest="since", type=_instant)
    backtest.add_argument("--to", dest="until", type=_instant, help="default: now")
    backtest.add_argument("--days", type=int, default=7, choices=range(1, MAX_DAYS + 1))
    backtest.add_argument("--seed", type=int, default=1)
    backtest.add_argument("--assumptions", help="TOML file with [assumptions]")
    backtest.add_argument(
        "--frictionless", action="store_true", help="no delay or failure (Phase 03 equivalence)"
    )
    backtest.add_argument("--no-sensitivity", action="store_true")
    backtest.add_argument("--by", required=True, help="who runs it")

    commands.add_parser("runs", help="recent runs")
    for name in ("show", "verify"):
        commands.add_parser(name).add_argument("run_id")
    return parser


def _strategies(repository: SimulationRepository, args: argparse.Namespace, now: datetime) -> None:
    if args.action == "import":
        found = load_simulation_file(args.file).strategy
        if found is None:
            raise SimulationFileError("the file has no [strategy] table")
        result = repository.add_strategy(found, created_by=args.by, now=now)
        state = "stored" if result.created else "unchanged"
        print(f"{result.key} v{result.version} {result.content_sha256[:12]} {state}")
    elif args.action == "list":
        stored = repository.strategies()
        if not stored:
            print("Nothing stored. Run: strategy import <file> --by <name>")
        for item in stored:
            v = item.version
            print(
                f"{v.label:40} {v.content_sha256[:12]} {item.created_at:%Y-%m-%d} {item.created_by}"
            )
    else:
        shown = repository.strategy(args.key, args.version)
        if shown is None:
            raise SimulationStoreError(f"no strategy {args.key!r}")
        print(f"--- {shown.version.label}  sha256 {shown.version.content_sha256}")
        print(shown.version.content.model_dump_json(indent=2))


def _backtest(
    repository: SimulationRepository, costs: CostRepository, args: argparse.Namespace
) -> None:
    settings = get_settings()
    stored = repository.strategy(args.key, args.version)
    if stored is None:
        raise SimulationStoreError(f"no strategy {args.key!r}")
    until = args.until or datetime.now(UTC)
    since = args.since or until - timedelta(days=args.days)
    if until - since > timedelta(days=MAX_DAYS):
        raise ValueError(f"a backtest covers at most {MAX_DAYS} days")
    assumptions = (
        ExecutionAssumptions.frictionless()
        if args.frictionless
        else load_assumptions(args.assumptions)
    )
    report = run_and_store(
        repository,
        costs.load(datetime.now(UTC)),
        BacktestRequest(
            strategy=stored,
            since=since,
            until=until,
            seed=args.seed,
            assumptions=assumptions,
            stale_after_seconds=settings.ingestion_stale_after,
            created_by=args.by,
            sensitivity=not args.no_sensitivity,
        ),
        timezone=settings.app_timezone,
        now=lambda: datetime.now(UTC),
    )
    outcome = report.outcome
    print(f"run {report.public_id}  PAPER  {stored.version.label}  seed {args.seed}")
    print(f"snapshots {outcome.snapshots} in {outcome.ticks} ticks", end="")
    print(f", {report.skipped_without_ads} skipped (ads past retention)")
    print(f"inputs  sha256 {outcome.inputs_sha256}")
    print(f"results sha256 {outcome.results_sha256}")
    print_metrics(report.metrics, stored.version.content.fiat)
    if report.sensitivity:
        print("sensitivity (net P&L, filled):")
        for s in report.sensitivity:
            print(f"  {s.name:15} {s.net_profit:>16f}  {s.filled:>5}  {s.description}")
    for line in run_limitations(None, outcome.cost_fingerprints):
        print(f"note: {line}")


def _runs(repository: SimulationRepository, costs: CostRepository, args: argparse.Namespace) -> int:
    if args.command == "runs":
        for listed in repository.list_runs(kind=None, limit=50):
            net = f"{listed.net_profit:f}" if listed.net_profit is not None else "-"
            print(
                f"{listed.public_id} {listed.kind.value:8} {listed.status:9} "
                f"{listed.strategy.label:30} {listed.started_at:%Y-%m-%d %H:%M} net {net}"
            )
        return 0
    run = repository.get_run(args.run_id)
    if run is None:
        raise SimulationStoreError(f"no run {args.run_id}")
    if args.command == "show":
        print(f"run {run.public_id}  PAPER  {run.kind.value} {run.status}  {run.strategy.label}")
        print(f"seed {run.seed}  assumptions sha256 {run.assumptions.sha256[:12]}")
        if run.metrics is not None:
            print_metrics(run.metrics, run.strategy.content.fiat)
        for line in run_limitations(run, run.cost_fingerprints):
            print(f"note: {line}")
        return 0
    settings = get_settings()
    result = verify(repository, costs.load(datetime.now(UTC)), run, timezone=settings.app_timezone)
    print(f"inputs  {'reproduced' if result.inputs_match else 'DIFFERENT'}")
    print(f"results {'reproduced' if result.results_match else 'DIFFERENT'}")
    print(f"costs   {'same' if result.costs_match else 'DIFFERENT (tariffs changed since)'}")
    if not result.inputs_match:
        print(f"note: {result.skipped_without_ads} snapshots have lost their ads to retention.")
    return 0 if result.reproduced else 3


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    url = settings.database_url.get_secret_value()
    parsed = make_url(url)
    print(f"database: {parsed.database} on {parsed.host}")
    db = Database(url, connect_timeout_seconds=settings.database_connect_timeout_seconds)
    repository = SimulationRepository(db)
    try:
        if args.command == "strategy":
            _strategies(repository, args, datetime.now(UTC))
        elif args.command == "backtest":
            _backtest(repository, CostRepository(db), args)
        else:
            return _runs(repository, CostRepository(db), args)
    except SQLAlchemyError as exc:
        print(f"database error: {type(exc).__name__}", file=sys.stderr)
        return 1
    except (
        SimulationFileError,
        SimulationStoreError,
        CostStoreError,
        ValueError,
        OSError,
    ) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
