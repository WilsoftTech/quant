"""Operator CLI for merchant ad actions on the operator's own Binance account (Phase 09).

ADR 0022 and 0023. The only entry point that can change an ad: the API, schedulers, Telegram and
AI code never load it. Every action is proposed, then confirmed by the enrolled operator with the
passphrase, a fresh authenticator code and (for a reprice) the price typed again. Dry run is the
default, and real writes stay impossible until every live-send gate of ADR 0022 §9 is met
(``LIVE_SEND_GATES_MET`` in ``app.providers.binance_merchant.client``).

Usage (from services/api)::

    uv run python -m scripts.merchant mfa enroll --by "Your Name"
    uv run python -m scripts.merchant mfa rotate --by "Your Name"
    uv run python -m scripts.merchant mfa reset --by "Your Name"
    uv run python -m scripts.merchant kill-switch status
    uv run python -m scripts.merchant kill-switch on --reason "..." --by "Your Name"
    uv run python -m scripts.merchant kill-switch off --reason "..." --by "Your Name"
    uv run python -m scripts.merchant key check
    uv run python -m scripts.merchant ads
    uv run python -m scripts.merchant propose reprice <advNo> --price 4310.50 \\
        --payment-method MTNMobileMoney --by "Your Name"
    uv run python -m scripts.merchant propose offline <advNo> --by "Your Name"
    uv run python -m scripts.merchant confirm <action id> --by "Your Name"
    uv run python -m scripts.merchant cancel <action id> --by "Your Name"
    uv run python -m scripts.merchant resolve <action id> --note "..." --by "Your Name"
    uv run python -m scripts.merchant recover <action id> --note "..." --by "Your Name"
    uv run python -m scripts.merchant actions [--limit 20]
    uv run python -m scripts.merchant show <action id>

The Binance app is always the first emergency path: take an ad offline there. ``propose offline``
plus ``confirm`` is the second; it also sets the kill switch.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.database.session import Database
from app.domain import totp
from app.domain.merchant_actions import merchant_key_problems
from app.providers.binance_merchant.client import (
    LIVE_SEND_GATES_MET,
    MerchantSignedClient,
    writes_allowed,
)
from app.providers.binance_merchant.provider import MerchantAds
from app.providers.errors import ProviderError
from app.services.merchant.config import merchant_config
from app.services.merchant.mfa import MfaError, check_passphrase_strength, seal
from app.services.merchant.repository import MerchantRepository
from app.services.merchant.store import MerchantStoreError, StoredAction
from app.services.merchant.workflow import (
    Credentials,
    MerchantActionError,
    MerchantWorkflow,
    authenticate,
    consume,
)

Prompt = Callable[[str], str]
#: Outcomes after which the ad is known to be as intended; anything else needs the operator.
CLEAN_OUTCOMES = frozenset({"PUBLISHED", "REPRICED_OFFLINE", "OFFLINE_DONE", "DRY_RUN_DONE"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scripts.merchant", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    mfa = sub.add_parser("mfa").add_subparsers(dest="action", required=True)
    for name in ("enroll", "rotate", "reset"):
        p = mfa.add_parser(name)
        p.add_argument("--by", required=True)

    kill = sub.add_parser("kill-switch").add_subparsers(dest="action", required=True)
    kill.add_parser("status")
    for name in ("on", "off"):
        p = kill.add_parser(name)
        p.add_argument("--reason", required=True)
        p.add_argument("--by", required=True)

    key = sub.add_parser("key").add_subparsers(dest="action", required=True)
    key.add_parser("check")
    sub.add_parser("ads", help="the operator's own ads (read only)")

    propose = sub.add_parser("propose").add_subparsers(dest="action", required=True)
    rep = propose.add_parser("reprice", help="a new price for one fixed-price ad")
    rep.add_argument("adv_no")
    rep.add_argument("--price", required=True)
    rep.add_argument("--payment-method", required=True)
    rep.add_argument("--by", required=True)
    off = propose.add_parser("offline", help="emergency: take one ad offline")
    off.add_argument("adv_no")
    off.add_argument("--by", required=True)

    for name in ("confirm", "cancel"):
        p = sub.add_parser(name)
        p.add_argument("id")
        p.add_argument("--by", required=True)
    for name in ("resolve", "recover"):
        p = sub.add_parser(name)
        p.add_argument("id")
        p.add_argument("--note", required=True)
        p.add_argument("--by", required=True)
    actions = sub.add_parser("actions")
    actions.add_argument("--limit", type=int, default=20)
    show = sub.add_parser("show")
    show.add_argument("id")
    return parser


def build_ads(settings: Settings) -> MerchantAds:
    key, secret = settings.binance_merchant_api_key, settings.binance_merchant_api_secret
    if key is None or secret is None:
        raise MerchantActionError("BINANCE_MERCHANT_API_KEY and _SECRET are required")
    client = MerchantSignedClient(
        base_url=settings.binance_sapi_base_url,
        api_key=key,
        api_secret=secret,
        timeout_seconds=settings.merchant_request_timeout_seconds,
        recv_window_ms=settings.binance_recv_window_ms,
        allow_writes=writes_allowed(
            acknowledged=settings.merchant_live_send_acknowledged,
            dry_run=settings.merchant_dry_run,
        ),
    )
    return MerchantAds(client)


def _describe(action: StoredAction) -> str:
    price = "" if action.new_price is None else f" {action.current_price:f} → {action.new_price:f}"
    mode = " [DRY RUN]" if action.dry_run else ""
    outcome = f" ({action.outcome_code})" if action.outcome_code else ""
    return (
        f"{action.public_id} {action.kind.value:10} ad {action.adv_no} "
        f"{action.state.value}{outcome}{price}{mode}"
    )


def _new_passphrase(prompt: Prompt) -> str:
    first = prompt("New passphrase (12+ characters): ")
    check_passphrase_strength(first)
    if prompt("Repeat the passphrase: ") != first:
        raise MfaError("the passphrases differ")
    return first


async def _run(
    args: argparse.Namespace, settings: Settings, repo: MerchantRepository, prompt: Prompt
) -> int:
    now = datetime.now(UTC)
    command, action = args.command, getattr(args, "action", None)

    # Storage-only commands (no Binance call).
    if command == "kill-switch" and action == "status":
        print("kill switch: " + ("ON" if repo.kill_switch_on() else "off"))
        return 0
    if command == "kill-switch" and action == "on":
        repo.set_kill_switch(on=True, by=args.by, reason=args.reason, at=now)
        print("kill switch: ON")
        return 0
    if command == "actions":
        for item in repo.list_actions(max(1, min(args.limit, 200))):
            print(_describe(item))
        return 0
    if command == "show":
        found = repo.get_action(args.id)
        if found is None:
            print("no such action", file=sys.stderr)
            return 1
        print(_describe(found))
        for event in repo.events(found.id):
            print(
                f"  {event.at:%Y-%m-%d %H:%M:%S} {event.event:18} {event.actor:12} {event.detail}"
            )
        return 0
    if command == "mfa":
        secret = totp.generate_secret()
        if action == "enroll":
            sealed = seal(secret, _new_passphrase(prompt))
            repo.enroll_operator(name=args.by, sealed=sealed, at=now, replace=False)
        else:
            replace_current = repo.active_operator()
            if replace_current is None:
                raise MerchantActionError("no operator is enrolled")
            if action == "rotate":
                creds = Credentials(prompt("Current passphrase: "), prompt("Current code: "))
                at = datetime.now(UTC)  # the time the code was submitted, not command start
                step = authenticate(repo, replace_current, creds, at)
                consume(repo, replace_current.id, step, at=at, purpose="mfa rotate")
            else:  # reset: no factors needed, so the kill switch goes on first
                repo.set_kill_switch(on=True, by=args.by, reason="MFA reset", at=now)
            sealed = seal(secret, _new_passphrase(prompt))
            repo.enroll_operator(name=args.by, sealed=sealed, at=now, replace=True)
        print("Add this to your authenticator app now (shown once):")
        print(totp.provisioning_uri(secret, account=args.by))
        return 0

    ads = build_ads(settings)
    try:
        workflow = MerchantWorkflow(
            store=repo,
            ads=ads,
            config=merchant_config(settings),
            clock=lambda: datetime.now(UTC),
        )
        if not ads.sends_writes:
            reason = "live-send gates open" if not LIVE_SEND_GATES_MET else "dry run"
            print(f"[DRY RUN: no write will be sent ({reason})]", file=sys.stderr)
        match command, action:
            case "key", "check":
                permissions = await ads.key_permissions()
                problems = merchant_key_problems(
                    permissions.flags,
                    ip_restricted=permissions.ip_restricted,
                    write_flag=settings.merchant_key_write_permission,
                )
                enabled = sorted(n for n, on in permissions.flags.items() if on)
                print(
                    f"enabled: {', '.join(enabled) or '-'}; IP-restricted: "
                    f"{permissions.ip_restricted}"
                )
                for problem in problems:
                    print(f"UNSAFE: {problem}")
                return 1 if problems else 0
            case "ads", _:
                codes = merchant_config(settings).status_codes
                for ad in await ads.list_ads():
                    status = ad.status(codes).value if codes else f"code {ad.status_code}"
                    print(
                        f"{ad.adv_no} {ad.side.value:4} {ad.asset}/{ad.fiat} "
                        f"{ad.price:f} type {ad.price_type} {status} "
                        f"{','.join(ad.payment_methods)}"
                    )
                return 0
            case "propose", "reprice":
                created = await workflow.propose_reprice(
                    adv_no=args.adv_no,
                    price=args.price,
                    payment_method_id=args.payment_method,
                    by=args.by,
                )
                print(_describe(created))
                print(
                    f"guardrails: {created.reference_price and 'passed'}; expires "
                    f"{created.expires_at:%H:%M:%S} UTC. Confirm with: confirm {created.public_id}"
                )
                return 0
            case "propose", "offline":
                created = await workflow.propose_offline(adv_no=args.adv_no, by=args.by)
                print("kill switch: ON")
                print(_describe(created))
                return 0
            case "confirm", _:
                found = repo.get_action(args.id)
                if found is None:
                    raise MerchantActionError("no such action")
                print(_describe(found))
                retyped = (
                    prompt("Type the new price exactly: ") if found.new_price is not None else None
                )
                creds = Credentials(
                    passphrase=prompt("Passphrase: "),
                    code=prompt("Authenticator code: "),
                    retyped_price=retyped,
                )
                result = await workflow.confirm_and_execute(args.id, by=args.by, creds=creds)
                print(_describe(result))
                if result.state.value in CLEAN_OUTCOMES:
                    return 0
                print(
                    f"ATTENTION: the action ended {result.state.value}. Check the ad in the "
                    "Binance app now and take it offline there if it is online.",
                    file=sys.stderr,
                )
                return 1
            case "kill-switch", "off":
                workflow.clear_kill_switch(
                    by=args.by,
                    reason=args.reason,
                    creds=Credentials(prompt("Passphrase: "), prompt("Authenticator code: ")),
                )
                print("kill switch: off")
                return 0
            case "cancel", _:
                print(_describe(workflow.cancel(args.id, by=args.by)))
                return 0
            case "resolve", _:
                print(_describe(workflow.resolve(args.id, by=args.by, note=args.note)))
                return 0
            case "recover", _:
                print(_describe(workflow.recover(args.id, by=args.by, note=args.note)))
                return 0
            case _:  # pragma: no cover - argparse requires a known command
                return 2
    finally:
        await ads.aclose()


def running_as_root() -> bool:
    """POSIX root (ADR 0023: the CLI never runs as root). Windows has no euid."""

    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def run(args: argparse.Namespace, settings: Settings, prompt: Prompt = getpass.getpass) -> int:
    if running_as_root():
        print("refused: the merchant CLI never runs as root", file=sys.stderr)
        return 2
    if not settings.merchant_actions_enabled:
        print("MERCHANT_ACTIONS_ENABLED is false: merchant actions are off", file=sys.stderr)
        return 2
    if settings.database_url is None:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    url = settings.database_url.get_secret_value()
    print(f"database: {make_url(url).database}", file=sys.stderr)
    db = Database(url, connect_timeout_seconds=settings.database_connect_timeout_seconds)
    try:
        return asyncio.run(_run(args, settings, MerchantRepository(db), prompt))
    except (MerchantActionError, MfaError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except ProviderError as exc:
        print(f"error: {exc.public_message} ({exc.code})", file=sys.stderr)
        return 1
    except MerchantStoreError as exc:
        print(f"database error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.dispose()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(args, get_settings())


if __name__ == "__main__":
    sys.exit(main())
