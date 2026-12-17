"""Zarinpal (زرین‌پال) v4 online payment gateway provider."""

from __future__ import annotations

import re
from typing import Any

from ..exceptions import ProviderAPIError
from .base import (
    BasePaymentProvider,
    CallbackPayload,
    InitiationResult,
    PaymentContext,
    ProviderField,
    VerificationResult,
)

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _validate_merchant_uuid(value: str) -> str:
    cleaned = str(value or "").strip()
    if not _UUID_RE.fullmatch(cleaned):
        raise ValueError("کد پذیرنده زرین‌پال (Merchant ID) باید یک UUID معتبر ۳۶ کاراکتری باشد.")
    return cleaned


class ZarinpalProvider(BasePaymentProvider):
    """Zarinpal v4 hosted gateway (inactive by default until enabled in Django Admin)."""

    code = "zarinpal"
    name = "Zarinpal"
    default_title = "درگاه پرداخت زرین‌پال"
    description = "پرداخت آنلاین بانکی از طریق درگاه زرین‌پال (نسخه ۴)"
    flow = "redirect"
    supported_types = frozenset({"direct"})
    default_active = False
    default_sort_order = 3
    config_schema = (
        ProviderField(
            name="merchant_id",
            label="شناسه پذیرنده زرین‌پال (Merchant ID)",
            field_type="password",
            secret=True,
            required=True,
            help_text="کد ۳۶ کاراکتری پذیرنده دریافتی از پنل زرین‌پال (به‌صورت رمزنگاری‌شده ذخیره می‌شود).",
            validator=_validate_merchant_uuid,
        ),
        ProviderField(
            name="sandbox",
            label="حالت آزمایشی (Sandbox)",
            field_type="bool",
            secret=False,
            required=False,
            default=False,
            help_text="در صورت فعال بودن، تراکنش‌ها از طریق سرور sandbox.zarinpal.com انجام می‌شوند.",
        ),
        ProviderField(
            name="timeout_seconds",
            label="مهلت پاسخ درگاه (ثانیه)",
            field_type="int",
            secret=False,
            required=False,
            default=15,
        ),
    )

    @staticmethod
    def _host(sandbox: bool) -> str:
        return "https://sandbox.zarinpal.com" if sandbox else "https://payment.zarinpal.com"

    def initiate(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        context: PaymentContext,
    ) -> InitiationResult:
        cleaned = self.validate_config(config, require_complete=True)
        sandbox = bool(cleaned.get("sandbox", False))
        host = self._host(sandbox)
        currency = "IRR" if str(transaction.currency).upper() == "IRR" else "IRT"

        metadata: dict[str, Any] = {}
        if context.payer_mobile:
            metadata["mobile"] = context.payer_mobile
        if context.payer_email:
            metadata["email"] = context.payer_email
        if transaction.external_reference:
            metadata["order_id"] = transaction.external_reference

        payload: dict[str, Any] = {
            "merchant_id": cleaned["merchant_id"],
            "amount": int(transaction.amount),
            "currency": currency,
            "callback_url": context.callback_url,
            "description": context.description or f"پرداخت {transaction.tracking_code}",
        }
        if metadata:
            payload["metadata"] = metadata

        _status, data = self._http_post(
            f"{host}/pg/v4/payment/request.json",
            payload,
            timeout=self.timeout_seconds(config),
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else {}
        code = body.get("code")
        authority = str(body.get("authority") or "").strip()
        if code != 100 or not authority:
            errors = data.get("errors")
            message = self._extract_error(errors, "ایجاد درخواست پرداخت در زرین‌پال ناموفق بود.")
            raise ProviderAPIError(message, provider_code=str(code or ""), response_data=data)

        return InitiationResult(
            flow=self.flow,
            payment_url=f"{host}/pg/StartPay/{authority}",
            provider_reference=authority,
            raw_response=data,
        )

    def parse_callback(self, request: Any) -> CallbackPayload:
        params = request.GET
        authority = str(params.get("Authority") or params.get("authority") or "").strip()
        status = str(params.get("Status") or params.get("status") or "").strip()
        return CallbackPayload(
            provider_reference=authority,
            is_cancelled=(status.upper() != "OK"),
            status_code=status,
            raw_params={k: v for k, v in params.items()},
        )

    def verify(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        callback: CallbackPayload,
    ) -> VerificationResult:
        cleaned = self.validate_config(config, require_complete=True)
        sandbox = bool(cleaned.get("sandbox", False))
        host = self._host(sandbox)
        authority = callback.provider_reference or transaction.provider_reference
        if not authority:
            raise ProviderAPIError("کد Authority زرین‌پال برای تایید تراکنش موجود نیست.")

        _status, data = self._http_post(
            f"{host}/pg/v4/payment/verify.json",
            {
                "merchant_id": cleaned["merchant_id"],
                "amount": int(transaction.amount),
                "authority": authority,
            },
            timeout=self.timeout_seconds(config),
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else {}
        code = body.get("code")
        if code not in (100, 101):
            message = self._extract_error(data.get("errors"), "پرداخت توسط زرین‌پال تایید نشد.")
            return VerificationResult(
                succeeded=False,
                response_code=str(code or ""),
                message=message,
                raw_response=data,
            )

        return VerificationResult(
            succeeded=True,
            ref_id=str(body.get("ref_id") or authority),
            card_pan=str(body.get("card_pan") or ""),
            response_code=str(code),
            message=str(body.get("message") or "پرداخت با موفقیت تایید شد."),
            already_verified=(code == 101),
            raw_response=data,
        )

    @staticmethod
    def _extract_error(errors: Any, fallback: str) -> str:
        if isinstance(errors, dict) and errors.get("message"):
            return str(errors["message"])
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict) and first.get("message"):
                return str(first["message"])
        return fallback
