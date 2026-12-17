"""Exceptions raised by django-iran-payment."""

from __future__ import annotations


class IranPaymentError(Exception):
    """Base exception for all django-iran-payment failures."""


class ProviderConfigurationError(IranPaymentError):
    """Raised when a payment gateway configuration or encryption key is invalid."""


class ProviderAPIError(IranPaymentError):
    """Raised when an external payment gateway API call fails or returns an error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str = "",
        response_data: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_code = provider_code
        self.response_data = response_data or {}


class PaymentStateError(IranPaymentError):
    """Raised when a transaction cannot transition from its current state."""


class InvalidCallbackError(IranPaymentError):
    """Raised when a payment callback token or payload fails validation."""
