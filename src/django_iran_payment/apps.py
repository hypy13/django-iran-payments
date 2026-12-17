"""Django AppConfig for django-iran-payment."""

from django.apps import AppConfig


class DjangoIranPaymentConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "django_iran_payment"
    verbose_name = "درگاه‌ها و تراکنش‌های پرداخت"

    def ready(self) -> None:
        from . import checks as _checks  # noqa: F401
        from .providers.registry import provider_registry

        provider_registry.autodiscover()
