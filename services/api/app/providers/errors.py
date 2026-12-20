"""Structured provider errors.

Providers raise these instead of returning partial or substitute data. The API layer maps them
to the standard error contract. ``public_message`` is safe to show to clients; ``detail`` is
for logs only (and is redacted by the logging filter).
"""

from __future__ import annotations

from typing import ClassVar


class ProviderError(Exception):
    code: ClassVar[str] = "PROVIDER_ERROR"
    http_status: ClassVar[int] = 502
    retryable: ClassVar[bool] = False
    public_message_template: ClassVar[str] = "The market-data provider returned an error."

    def __init__(self, provider_id: str, detail: str | None = None) -> None:
        super().__init__(detail or self.public_message_template)
        self.provider_id = provider_id
        self.detail = detail

    @property
    def public_message(self) -> str:
        return self.public_message_template


class ProviderNotConfiguredError(ProviderError):
    code = "PROVIDER_NOT_CONFIGURED"
    http_status = 503
    public_message_template = "The market-data provider is not enabled or not configured."


class ProviderUnavailableError(ProviderError):
    code = "PROVIDER_UNAVAILABLE"
    http_status = 503
    retryable = True
    public_message_template = "The market-data provider is currently unavailable."


class ProviderTimeoutError(ProviderUnavailableError):
    code = "PROVIDER_TIMEOUT"
    http_status = 504
    public_message_template = "The market-data provider did not respond in time."


class ProviderRateLimitedError(ProviderUnavailableError):
    code = "PROVIDER_RATE_LIMITED"
    http_status = 503
    public_message_template = "The market-data provider is rate limiting requests."


class ProviderResponseError(ProviderError):
    """The provider answered, but the payload was invalid or reported failure."""

    code = "PROVIDER_INVALID_RESPONSE"
    http_status = 502
    public_message_template = "The market-data provider returned an invalid response."


class CapabilityNotSupportedError(ProviderError):
    code = "CAPABILITY_NOT_SUPPORTED"
    http_status = 501
    public_message_template = "This capability is not supported by the provider."


class MarketNotSupportedError(ProviderError):
    code = "MARKET_NOT_SUPPORTED"
    http_status = 404
    public_message_template = "This market is not supported by the provider."
