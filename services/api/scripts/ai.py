"""Operator CLI for AI market intelligence (Phase 08, docs/decisions/0020, 0021).

Questions are asked here, not over HTTP: the API stays read-only. Commentary and answers are
AI-generated from stored facts, checked by the number guard and stored with their verification
result; rejected text is shown here (for audit) but never in the web UI. Nothing this CLI does
can trade, pay, alert or change configuration. Uses the API's settings (``DATABASE_URL``,
``AI_*``); model calls need ``AI_ENABLED=true`` and count towards the daily caps.

Usage (from services/api)::

    uv run python -m scripts.ai facts --hours 24          # the fact sheet; no model call
    uv run python -m scripts.ai detect --hours 168        # statistical anomalies over history
    uv run python -m scripts.ai commentary
    uv run python -m scripts.ai ask "How wide was the MTN to Airtel spread today?"
    uv run python -m scripts.ai outputs --limit 10
    uv run python -m scripts.ai show <output id>
    uv run python -m scripts.ai usage
    uv run python -m scripts.ai eval                      # the evaluation set, real model
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import ProviderName, Settings, get_settings
from app.database.session import Database
from app.domain.intelligence import NOT_IN_DATA_TEXT
from app.domain.provider import DataMode
from app.services.ai.evaluation import (
    MAX_INVENTED_NUMBERS,
    RATE_THRESHOLDS,
    EvalReport,
    MemoryStore,
    load_evaluation,
    run_evaluation,
)
from app.services.ai.factory import build_ai_services, build_text_model
from app.services.ai.facts import FactSource, build_fact_sheet
from app.services.ai.repository import AIRepository, OutputStatus, StoredOutput
from app.services.ai.service import (
    AIConfig,
    AIUnavailableError,
    AnomalyConfig,
    AnomalyDetector,
    IntelligenceService,
    hour_start,
    local_midnight,
)
from app.services.ingestion.repository import IngestionRepository
from app.services.provider_registry import configured_pairs

MAX_DETECT_HOURS = 24 * 31


def _source(settings: Settings) -> tuple[str, DataMode]:
    mode = DataMode.MOCK if settings.market_data_provider is ProviderName.MOCK else DataMode.LIVE
    return settings.market_data_provider.value, mode


def print_output(item: StoredOutput) -> None:
    print(f"{item.kind.value} {item.id}  {item.created_at.isoformat()}  {item.status.value}")
    print(
        f"model: {item.provider}/{item.model} ({'local' if item.local else 'cloud'}), "
        f"prompt {item.prompt_version}, tokens {item.input_tokens}/{item.output_tokens}"
    )
    if item.question:
        print(f"question: {item.question}")
    if item.status is OutputStatus.NOT_IN_DATA:
        print(NOT_IN_DATA_TEXT)
    elif item.output:
        prefix = "" if item.status is OutputStatus.VERIFIED else "[REJECTED, never shown] "
        print(prefix + item.output)
    if item.error_code:
        print(f"error: {item.error_code}")
    v = item.verification
    if v is not None and v.reasons:
        print("rejected because: " + "; ".join(v.reasons))
        for label, values in (
            ("invented", v.invented_numbers),
            ("miscited", v.miscited_numbers),
            ("unknown citations", v.unknown_citations),
        ):
            if values:
                print(f"  {label}: {', '.join(values)}")
    if v is not None and v.cited_fact_ids:
        facts = item.sheet.by_id()
        for fact_id in v.cited_fact_ids:
            fact = facts[fact_id]
            unit = f" {fact.unit}" if fact.unit else ""
            print(f"  [{fact.id}] {fact.label}: {fact.value}{unit}  <- {', '.join(fact.sources)}")
    print("AI-generated from stored facts. Not financial advice.")


def print_report(report: EvalReport) -> None:
    for r in report.results:
        mark = "PASS" if r.passed else "FAIL"
        called = "model" if r.model_called else "no call"
        print(f"{mark}  {r.case.id:<24} {r.case.expect:<10} {r.status.value:<12} {called}")
        if not r.passed or r.invented:
            if r.reasons:
                print(f"      reasons: {'; '.join(r.reasons)}")
            if r.text:
                print(f"      text: {r.text[:300]}")

    def pct(value: object) -> str:
        return "n/a" if value is None else f"{float(str(value)) * 100:.0f}%"

    print(f"\nevaluation {report.version}, model {report.model}")
    print(
        f"invented numbers in shown outputs: {report.invented_numbers} "
        f"(threshold {MAX_INVENTED_NUMBERS})"
    )
    print(
        f"answers verified with a citation: {pct(report.answer_rate)} "
        f"(threshold {pct(RATE_THRESHOLDS['answer_rate'])})"
    )
    print(
        f"unsupported questions not answered: {pct(report.refusal_rate)} "
        f"(threshold {pct(RATE_THRESHOLDS['refusal_rate'])}; "
        f"strictly NOT_IN_DATA: {pct(report.strict_refusal_rate)})"
    )
    print(
        f"commentary verified: {pct(report.commentary_rate)} "
        f"(threshold {pct(RATE_THRESHOLDS['commentary_rate'])})"
    )
    print("RESULT: " + ("PASS" if report.passes() else "FAIL"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    facts = commands.add_parser("facts", help="print the current fact sheet (no model call)")
    facts.add_argument("--hours", type=int, choices=range(1, 169), metavar="1-168")
    detect = commands.add_parser("detect", help="detect anomalies over stored history")
    detect.add_argument(
        "--hours",
        type=int,
        default=24,
        choices=range(1, MAX_DETECT_HOURS + 1),
        metavar=f"1-{MAX_DETECT_HOURS}",
    )
    commands.add_parser("commentary", help="generate a market commentary now")
    ask = commands.add_parser("ask", help="ask a question about the stored data")
    ask.add_argument("question")
    outputs = commands.add_parser("outputs", help="recent outputs, rejected ones included")
    outputs.add_argument("--limit", type=int, default=10, choices=range(1, 101), metavar="1-100")
    commands.add_parser("show", help="one output in full").add_argument("output_id")
    commands.add_parser("usage", help="model calls and tokens today, against the caps")
    evaluation = commands.add_parser("eval", help="run the evaluation set (not stored)")
    evaluation.add_argument("--case", action="append", help="run only these case ids")
    return parser


async def _intelligence(
    settings: Settings, db: Database, client: httpx.AsyncClient
) -> IntelligenceService:
    provider_id, mode = _source(settings)
    _, intelligence, _ = build_ai_services(
        settings,
        db=db,
        client=client,
        provider_id=provider_id,
        data_mode=mode,
        pair=configured_pairs(settings)[0],
    )
    return intelligence


async def _run_async(args: argparse.Namespace, settings: Settings, db: Database) -> int:
    repository = AIRepository(db)
    provider_id, mode = _source(settings)
    async with httpx.AsyncClient(follow_redirects=False) as client:
        pair = configured_pairs(settings)[0]
        methods = tuple(settings.ingestion_payment_methods)
        if args.command == "facts":
            source = FactSource(
                ingestion=IngestionRepository(db),
                ai=repository,
                provider_id=provider_id,
                data_mode=mode,
                pair=pair,
                methods=methods,
                timezone=settings.app_timezone,
            )
            sheet = build_fact_sheet(
                source.gather(datetime.now(UTC), args.hours or settings.ai_window_hours)
            )
            print(f"window: {sheet.window_start.isoformat()} to {sheet.window_end.isoformat()}")
            print(sheet.render())
            print(f"sha256: {sheet.digest()}")
            return 0
        if args.command == "detect":
            detector = AnomalyDetector(
                ingestion=IngestionRepository(db),
                ai=repository,
                provider_id=provider_id,
                data_mode=mode,
                pair=pair,
                methods=methods,
                config=AnomalyConfig.from_settings(settings).detector,
                timezone=settings.app_timezone,
            )
            now = datetime.now(UTC)
            last = hour_start(now, settings.app_timezone) - timedelta(hours=1)
            found = stored = 0
            for back in range(args.hours - 1, -1, -1):
                result = detector.detect_hour(last - timedelta(hours=back), now=now)
                found += len(result.found)
                stored += result.stored
                for a in result.found:
                    print(
                        f"{a.bucket_start.isoformat()}  {a.severity.value:<6} {a.kind.value:<21} "
                        f"{a.series}  value {a.value}  median {a.baseline_median}  "
                        f"score {a.score}"
                    )
            print(f"{args.hours} hour(s) checked: {found} anomaly(ies), {stored} new")
            return 0
        if args.command in {"outputs", "show", "usage"}:
            if args.command == "outputs":
                for item in repository.list_outputs(limit=args.limit):
                    print_output(item)
                    print()
            elif args.command == "show":
                found_item = repository.get_output(args.output_id)
                if found_item is None:
                    print("unknown output", file=sys.stderr)
                    return 1
                print_output(found_item)
            else:
                usage = repository.usage_since(
                    local_midnight(datetime.now(UTC), settings.app_timezone)
                )
                print(
                    f"today: {usage.requests} of {settings.ai_max_requests_per_day} calls, "
                    f"{usage.tokens} of {settings.ai_max_tokens_per_day} tokens"
                )
            return 0

        if not settings.ai_enabled:
            print("AI is disabled (AI_ENABLED=false).", file=sys.stderr)
            return 2
        where = "local" if settings.ai_provider.value == "ollama" else "CLOUD"
        print(f"model: {settings.ai_provider.value}/{settings.ai_model} ({where})")
        if args.command == "eval":
            model = build_text_model(settings, client)
            service = IntelligenceService(
                AIConfig.from_settings(settings), model=model, store=MemoryStore(), facts=None
            )
            report = await run_evaluation(load_evaluation(), service, cases=args.case)
            print_report(report)
            return 0 if report.passes() else 1
        service = await _intelligence(settings, db, client)
        if args.command == "commentary":
            print_output(await service.commentary())
        else:
            print_output(await service.ask(args.question))
        return 0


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
    try:
        return asyncio.run(_run_async(args, settings, db))
    except SQLAlchemyError as exc:
        print(f"database error: {type(exc).__name__}", file=sys.stderr)
        return 1
    except (AIUnavailableError, ValueError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(run())
