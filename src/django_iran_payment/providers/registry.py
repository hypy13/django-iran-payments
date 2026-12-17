"""Plugin registry supporting built-in providers, Django settings, and Python entry points."""

from __future__ import annotations

import logging
from importlib.metadata import entry_points
from typing import Type

from django.utils.module_loading import import_string

from ..conf import app_settings
from .base import BasePaymentProvider

logger = logging.getLogger(__name__)

ENTRYPOINT_GROUP = "django_iran_payment.providers"


class ProviderRegistry:
    """Thread-safe registry of available payment provider plugins."""

    def __init__(self) -> None:
        self._providers: dict[str, Type[BasePaymentProvider]] = {}
        self._discovered = False

    def register(self, provider_cls: Type[BasePaymentProvider], *, replace: bool = True) -> Type[BasePaymentProvider]:
        if not isinstance(provider_cls, type) or not issubclass(provider_cls, BasePaymentProvider):
            raise TypeError(f"{provider_cls!r} must subclass BasePaymentProvider")
        if not provider_cls.code:
            raise ValueError(f"{provider_cls.__name__} must define a non-empty 'code'")
        if not replace and provider_cls.code in self._providers:
            return self._providers[provider_cls.code]
        self._providers[provider_cls.code] = provider_cls
        return provider_cls

    def unregister(self, code: str) -> None:
        self._providers.pop(code, None)

    def reload(self) -> None:
        self._providers.clear()
        self._discovered = False
        self.autodiscover()

    def autodiscover(self) -> None:
        if self._discovered:
            return
        from .card_to_card import CardToCardProvider
        from .zarinpal import ZarinpalProvider
        from .zibal import ZibalProvider

        for builtin in (CardToCardProvider, ZibalProvider, ZarinpalProvider):
            self.register(builtin, replace=False)

        self._load_entrypoints()
        self._load_extra_providers()
        self._discovered = True

    def _load_entrypoints(self) -> None:
        try:
            eps = entry_points(group=ENTRYPOINT_GROUP)
        except Exception:  # pragma: no cover - defensive across Python versions
            return
        for ep in eps:
            try:
                loaded = ep.load()
                if isinstance(loaded, type) and issubclass(loaded, BasePaymentProvider):
                    self.register(loaded, replace=False)
            except Exception as exc:
                logger.warning("Failed to load django_iran_payment provider entry point %r: %s", ep.name, exc)

    def _load_extra_providers(self) -> None:
        for item in app_settings.EXTRA_PROVIDERS or ():
            provider_cls = import_string(item) if isinstance(item, str) else item
            self.register(provider_cls, replace=True)

    def get(self, code: str) -> BasePaymentProvider | None:
        self.autodiscover()
        cls = self._providers.get(code)
        return cls() if cls is not None else None

    def get_class(self, code: str) -> Type[BasePaymentProvider] | None:
        self.autodiscover()
        return self._providers.get(code)

    def list_providers(self) -> list[BasePaymentProvider]:
        self.autodiscover()
        return [cls() for cls in sorted(self._providers.values(), key=lambda c: (c.default_sort_order, c.code))]

    def choices(self) -> tuple[tuple[str, str], ...]:
        self.autodiscover()
        return tuple(
            (cls.code, cls.default_title or cls.name or cls.code)
            for cls in sorted(self._providers.values(), key=lambda c: (c.default_sort_order, c.code))
        )


provider_registry = ProviderRegistry()


def get_provider(code: str) -> BasePaymentProvider | None:
    """Return an instantiated provider for ``code`` or None if unregistered."""
    return provider_registry.get(code)


def get_provider_choices() -> tuple[tuple[str, str], ...]:
    """Return Django model field choices for all registered providers."""
    return provider_registry.choices()
