"""Workflow configuration from settings (Phase 09)."""

from __future__ import annotations

from datetime import timedelta

from app.core.config import Settings
from app.domain.merchant_actions import PriceLimits, StatusCodes
from app.services.merchant.workflow import MerchantConfig


def merchant_config(settings: Settings) -> MerchantConfig:
    online, offline = settings.merchant_status_online_code, settings.merchant_status_offline_code
    codes = (
        None if online is None or offline is None else StatusCodes(online=online, offline=offline)
    )
    return MerchantConfig(
        status_codes=codes,
        limits=PriceLimits(
            max_deviation_bps=settings.merchant_max_price_deviation_bps,
            max_undercut_bps=settings.merchant_max_undercut_bps,
            max_step_bps=settings.merchant_max_price_step_bps,
            max_age=timedelta(seconds=settings.market_data_max_age_seconds),
        ),
        daily_cap=settings.merchant_daily_action_cap,
        min_interval=timedelta(seconds=settings.merchant_min_interval_seconds),
        validity=timedelta(seconds=settings.merchant_proposal_validity_seconds),
        dry_run=settings.merchant_dry_run,
        write_flag=settings.merchant_key_write_permission,
        timezone=settings.app_timezone,
    )
