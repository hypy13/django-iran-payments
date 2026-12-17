"""Dynamic settings wrapper for django-iran-payment."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.test.signals import setting_changed
from django.utils.module_loading import import_string

DEFAULTS: dict[str, Any] = {
    "ENCRYPTION_KEY": None,
    "EXTRA_PROVIDERS": (),
    "DEFAULT_CURRENCY": "IRT",
    "HTTP_TIMEOUT_SECONDS": 15,
    "CALLBACK_BASE_URL": None,
    "SUCCESS_REDIRECT_URL": "/",
    "FAILURE_REDIRECT_URL": "/",
    "RETURN_URL_RESOLVER": None,
    "CALLBACK_STATE_MAX_AGE": 7 * 24 * 60 * 60,
    "RECEIPT_UPLOAD_TO": "iran_payment/receipts/%Y/%m/",
    "ALLOW_PUBLIC_RECEIPT_UPLOAD": True,
    "REJECT_MOVES_TO_FAILED": False,
}


class AppSettings:
    """Read configuration from ``settings.IRAN_PAYMENT`` with typed defaults."""

    def __init__(self, namespace: str = "IRAN_PAYMENT", defaults: dict[str, Any] | None = None) -> None:
        self.namespace = namespace
        self.defaults = defaults or DEFAULTS

    @property
    def user_settings(self) -> dict[str, Any]:
        return getattr(settings, self.namespace, {}) or {}

    def __getattr__(self, attr: str) -> Any:
        if attr not in self.defaults:
            raise AttributeError(f"Invalid IRAN_PAYMENT setting: {attr!r}")
        user = self.user_settings
        value = user[attr] if attr in user else self.defaults[attr]
        if attr == "RETURN_URL_RESOLVER" and isinstance(value, str) and value:
            return import_string(value)
        return value


app_settings = AppSettings()


def _reload_settings(**kwargs: Any) -> None:
    if kwargs.get("setting") in {"IRAN_PAYMENT", "SECRET_KEY"}:
        from .crypto import clear_cipher_cache
        from .providers.registry import provider_registry

        clear_cipher_cache()
        if kwargs.get("setting") == "IRAN_PAYMENT":
            provider_registry.reload()


setting_changed.connect(_reload_settings)
