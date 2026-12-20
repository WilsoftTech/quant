"""Run ONE ingestion cycle with the configured provider and print a sanitized summary.

Manual use only (never in CI). Uses the same settings as the API (``services/api/.env`` and
environment variables). With a database configured, the snapshots are stored exactly as the
scheduler would store them; ``--dry-run`` skips storage. Advertiser nicknames are never printed.

Usage (from services/api)::

    uv run python -m scripts.ingest_once --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets

from app.core.config import get_settings
from app.services.container import build_container
from app.services.ingestion.service import IngestionService
from app.services.ingestion.views import latest_snapshots


async def run(dry_run: bool) -> dict[str, object]:
    settings = get_settings()
    container = build_container(settings)
    key = settings.advertiser_pseudonym_key
    service = IngestionService(
        config=container.ingestion.config,
        registry=container.registry,
        repository=None if dry_run else container.repository,
        queries=container.ingestion.queries,
        # A dry run without a configured key uses a throwaway key (nothing is stored).
        pseudonym_key=(
            key.get_secret_value().encode() if key is not None else secrets.token_bytes(32)
        ),
    )
    try:
        report = await service.run_cycle()
    finally:
        await container.aclose()
    return {
        "provider": service.provider_id,
        "data_mode": service.data_mode.value,
        "outcome": report.outcome.value,
        "attempted": report.attempted,
        "succeeded": report.succeeded,
        "rate_limited": report.rate_limited,
        "error_codes": list(report.error_codes),
        "stored": not dry_run and container.repository is not None,
        "slices": [
            {
                "slice": view.key,
                "freshness": view.freshness.state.value,
                "ads": len(view.advertisements),
                "best_price": str(view.summary.best_price) if view.summary else None,
                "error": view.last_error_code,
            }
            for view in latest_snapshots(service)
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="do not write to the database")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.dry_run)), indent=2))


if __name__ == "__main__":
    main()
