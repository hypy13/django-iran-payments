"""Django system checks for django-iran-payment."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core import checks


@checks.register(checks.Tags.security)
def check_encryption_configuration(app_configs: Any, **kwargs: Any) -> list[checks.CheckMessage]:
    """Warn in production if database encryption falls back to an insecure SECRET_KEY."""
    messages: list[checks.CheckMessage] = []
    iran_payment = getattr(settings, "IRAN_PAYMENT", {}) or {}
    has_explicit_key = bool(iran_payment.get("ENCRYPTION_KEY"))
    secret_key = str(getattr(settings, "SECRET_KEY", "") or "")
    if not has_explicit_key and not settings.DEBUG:
        if not secret_key or "insecure" in secret_key or len(secret_key) < 32:
            messages.append(
                checks.Warning(
                    "django-iran-payment uses SECRET_KEY to encrypt gateway credentials in the database when IRAN_PAYMENT['ENCRYPTION_KEY'] is unset, and SECRET_KEY appears weak or insecure.",
                    hint="Set a strong persistent DJANGO_SECRET_KEY or configure IRAN_PAYMENT['ENCRYPTION_KEY'].",
                    id="django_iran_payment.W001",
                )
            )
    if "django.contrib.contenttypes" not in settings.INSTALLED_APPS:
        messages.append(
            checks.Error(
                "'django.contrib.contenttypes' must be in INSTALLED_APPS for django-iran-payment GenericForeignKey references.",
                id="django_iran_payment.E001",
            )
        )
    return messages


@checks.register()
def check_registered_providers(app_configs: Any, **kwargs: Any) -> list[checks.CheckMessage]:
    """Verify all registered payment providers expose valid metadata."""
    from .providers.registry import provider_registry

    errors: list[checks.CheckMessage] = []
    for provider in provider_registry.list_providers():
        if not provider.code:
            errors.append(
                checks.Error(
                    f"Payment provider {provider.__class__.__name__} must define a non-empty 'code'.",
                    id="django_iran_payment.E002",
                )
            )
    return errors
