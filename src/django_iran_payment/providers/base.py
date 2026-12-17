"""Base classes, schemas, and transport helpers for payment provider plugins."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError

from ..conf import app_settings
from ..exceptions import ProviderAPIError, ProviderConfigurationError


@dataclass(frozen=True)
class ProviderField:
    """Declarative configuration field for schema-driven Admin forms and validation."""

    name: str
    label: str
    field_type: str = "text"  # "text" | "password" | "bool" | "int" | "textarea" | "choice"
    secret: bool = False
    required: bool = False
    default: Any = ""
    help_text: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    validator: Callable[[Any], Any] | None = None


@dataclass(frozen=True)
class PaymentContext:
    """Normalized request context passed to providers during payment initiation."""

    callback_url: str
    return_url: str = ""
    description: str = ""
    payer_mobile: str = ""
    payer_email: str = ""
    payer_name: str = ""
    client_ip: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InitiationResult:
    """Normalized output from initiating a payment with a provider."""

    flow: str  # "redirect" | "manual_receipt"
    payment_url: str = ""
    provider_reference: str = ""
    instructions: dict[str, Any] = field(default_factory=dict)
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CallbackPayload:
    """Normalized data extracted from a gateway return callback request."""

    provider_reference: str
    is_cancelled: bool = False
    status_code: str = ""
    raw_params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VerificationResult:
    """Normalized outcome of verifying a payment with a provider."""

    succeeded: bool
    ref_id: str = ""
    card_pan: str = ""
    response_code: str = ""
    message: str = ""
    already_verified: bool = False
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SettlementResult:
    """Normalized outcome of settling an authorized payment (when required)."""

    succeeded: bool
    ref_id: str = ""
    response_code: str = ""
    message: str = ""
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RefundResult:
    """Normalized outcome of refunding a completed payment."""

    succeeded: bool
    refund_reference: str = ""
    message: str = ""
    raw_response: dict[str, Any] = field(default_factory=dict)


def default_http_json_post(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
) -> tuple[int, dict[str, Any]]:
    """Send an HTTPS JSON POST request using Python's stdlib urllib."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ProviderConfigurationError(f"Unsupported non-HTTPS gateway URL: {url!r}")

    req_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "django-iran-payment/0.1",
    }
    if headers:
        req_headers.update(headers)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=req_headers, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw_body = response.read()
            status_code = response.status
    except HTTPError as exc:
        raw_body = exc.read()
        data = _decode_json_dict(raw_body)
        raise ProviderAPIError(
            f"درگاه پرداخت با کد خطای {exc.code} پاسخ داد.",
            status_code=exc.code,
            response_data=data,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ProviderAPIError("ارتباط با سرور درگاه پرداخت برقرار نشد.") from exc

    data = _decode_json_dict(raw_body)
    if data is None:
        raise ProviderAPIError("پاسخ دریافتی از درگاه پرداخت قالب JSON معتبر ندارد.", status_code=status_code)
    return status_code, data


def _decode_json_dict(raw_body: bytes) -> dict[str, Any] | None:
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


class BasePaymentProvider(ABC):
    """Strategy interface implemented by every payment provider plugin."""

    code: str = ""
    name: str = ""
    default_title: str = ""
    description: str = ""
    flow: str = "redirect"  # "redirect" | "manual_receipt"
    supported_types: frozenset[str] = frozenset({"direct"})
    default_active: bool = False
    default_sort_order: int = 10
    supports_refund: bool = False
    config_schema: tuple[ProviderField, ...] = ()

    def __init__(self, http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None) -> None:
        self._http_post = http_post or default_http_json_post

    @classmethod
    def secret_field_names(cls) -> frozenset[str]:
        return frozenset(field.name for field in cls.config_schema if field.secret)

    @classmethod
    def public_field_names(cls) -> frozenset[str]:
        return frozenset(field.name for field in cls.config_schema if not field.secret)

    def split_config(self, merged_config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Split a merged configuration dict into (public_settings, encrypted_credentials)."""
        public: dict[str, Any] = {}
        secrets: dict[str, Any] = {}
        secret_names = self.secret_field_names()
        for field_def in self.config_schema:
            if field_def.name not in merged_config:
                continue
            value = merged_config[field_def.name]
            if field_def.name in secret_names:
                secrets[field_def.name] = value
            else:
                public[field_def.name] = value
        return public, secrets

    def validate_config(self, config: dict[str, Any], *, require_complete: bool = False) -> dict[str, Any]:
        """Validate and normalize provider-specific settings and credentials."""
        cleaned: dict[str, Any] = {}
        errors: dict[str, list[str]] = {}

        for field_def in self.config_schema:
            raw_value = config.get(field_def.name, field_def.default)
            if field_def.field_type == "bool":
                value: Any = bool(raw_value)
            elif field_def.field_type == "int":
                if raw_value in ("", None):
                    value = field_def.default if field_def.default != "" else None
                else:
                    try:
                        value = int(raw_value)
                    except (TypeError, ValueError):
                        errors.setdefault(field_def.name, []).append("لطفاً یک عدد صحیح وارد کنید.")
                        continue
            else:
                value = "" if raw_value is None else str(raw_value).strip()

            is_missing = value in ("", None)
            if require_complete and field_def.required and is_missing:
                errors.setdefault(field_def.name, []).append(f"فیلد «{field_def.label}» برای فعال‌سازی الزامی است.")
                continue

            if not is_missing and field_def.validator is not None:
                try:
                    value = field_def.validator(value)
                except ValueError as exc:
                    errors.setdefault(field_def.name, []).append(str(exc))
                    continue

            cleaned[field_def.name] = value

        if errors:
            raise ValidationError(errors)
        return cleaned

    def is_configured(self, config: dict[str, Any]) -> bool:
        """Return True when all required provider fields are validly populated."""
        try:
            self.validate_config(config, require_complete=True)
            return True
        except ValidationError:
            return False

    def get_public_details(self, config: dict[str, Any]) -> dict[str, Any]:
        """Return safe, non-secret metadata for API exposure before checkout."""
        return {"flow": self.flow}

    @staticmethod
    def amount_in_rial(amount: int, currency: str) -> int:
        """Convert IRT (Toman) or IRR (Rial) to Rial."""
        if str(currency).upper() == "IRR":
            return int(amount)
        return int(amount) * 10

    def timeout_seconds(self, config: dict[str, Any]) -> int:
        raw = config.get("timeout_seconds") or app_settings.HTTP_TIMEOUT_SECONDS
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return 15

    @abstractmethod
    def initiate(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        context: PaymentContext,
    ) -> InitiationResult:
        """Initiate a payment session or generate offline transfer instructions."""

    def parse_callback(self, request: Any) -> CallbackPayload:
        """Extract provider callback parameters from an incoming Django HttpRequest."""
        return CallbackPayload(provider_reference="", raw_params={})

    def validate_callback(self, *, transaction: Any, callback: CallbackPayload) -> None:
        """Validate the callback against the stored transaction before acting on it."""

    def verify(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        callback: CallbackPayload,
    ) -> VerificationResult:
        """Verify payment status directly with the provider API."""
        raise NotImplementedError(f"Provider {self.code!r} does not implement online verification.")

    def settle(self, *, transaction: Any, config: dict[str, Any]) -> SettlementResult:
        """Optional explicit settlement step after verification."""
        return SettlementResult(succeeded=True, ref_id=transaction.ref_id)

    def refund(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        amount: int | None = None,
    ) -> RefundResult:
        """Optional refund hook for providers that support API refunds."""
        raise NotImplementedError(f"Provider {self.code!r} does not support automated refunds.")
