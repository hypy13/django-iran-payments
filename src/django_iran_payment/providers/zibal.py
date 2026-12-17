"""Zibal (زیبال) v1 online payment gateway provider."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError

from ..exceptions import InvalidCallbackError, ProviderAPIError, ProviderConfigurationError
from .base import (
    BasePaymentProvider,
    CallbackPayload,
    InitiationResult,
    PaymentContext,
    ProviderField,
    VerificationResult,
)

ZIBAL_REQUEST_URL = "https://gateway.zibal.ir/v1/request"
ZIBAL_VERIFY_URL = "https://gateway.zibal.ir/v1/verify"
ZIBAL_INQUIRY_URL = "https://gateway.zibal.ir/v1/inquiry"
ZIBAL_START_URL = "https://gateway.zibal.ir/start/{track_id}"

_ZIBAL_ERRORS = {
    102: "کد پذیرنده (merchant) در زیبال یافت نشد.",
    103: "پذیرنده در زیبال غیرفعال است.",
    104: "پذیرنده نامعتبر است.",
    105: "مبلغ پرداخت باید بیشتر از ۱٬۰۰۰ ریال باشد.",
    106: "آدرس بازگشت (callbackUrl) نامعتبر است.",
    113: "مبلغ تراکنش از سقف مجاز زیبال بیشتر است.",
    201: "این تراکنش قبلاً تایید شده است.",
    202: "سفارش پرداخت نشده یا ناموفق بوده است.",
    203: "شناسه پیگیری (trackId) نامعتبر است.",
}


def _positive_integer(value: Any) -> int | None:
    # The length limit also matches the stored provider reference field.
    if type(value) is int:
        return value if 0 < value < 10**160 else None
    if isinstance(value, str) and len(value) <= 160 and value.isascii() and value.isdecimal():
        return int(value) or None
    return None


class ZibalProvider(BasePaymentProvider):
    """Zibal v1 hosted gateway (inactive by default until enabled in Django Admin)."""

    code = "zibal"
    name = "Zibal"
    default_title = "درگاه پرداخت زیبال"
    description = "پرداخت آنلاین بانکی از طریق درگاه زیبال"
    flow = "redirect"
    supported_types = frozenset({"direct"})
    default_active = False
    default_sort_order = 2
    config_schema = (
        ProviderField(
            name="merchant",
            label="کد پذیرنده زیبال (Merchant)",
            field_type="password",
            secret=True,
            required=False,
            help_text="کد پذیرنده دریافتی از پنل زیبال. برای فعال‌سازی در حالت واقعی الزامی است.",
        ),
        ProviderField(
            name="sandbox",
            label="حالت آزمایشی (Sandbox)",
            field_type="bool",
            secret=False,
            required=False,
            default=False,
            help_text="در حالت آزمایشی، همیشه از پذیرنده «zibal» استفاده می‌شود.",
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

    def validate_config(self, config: dict[str, Any], *, require_complete: bool = False) -> dict[str, Any]:
        cleaned = super().validate_config(config, require_complete=require_complete)
        if require_complete and not cleaned["sandbox"] and cleaned["merchant"].lower() in ("", "zibal"):
            raise ValidationError({"merchant": "برای فعال‌سازی در حالت واقعی، کد پذیرنده واقعی زیبال الزامی است."})
        return cleaned

    def _merchant_key(self, config: dict[str, Any]) -> str:
        try:
            cleaned = self.validate_config(config, require_complete=True)
        except ValidationError as exc:
            raise ProviderConfigurationError(" ".join(exc.messages)) from exc
        return "zibal" if cleaned["sandbox"] else cleaned["merchant"]

    def _post(self, url: str, payload: dict[str, Any], config: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, data = self._http_post(url, payload, timeout=self.timeout_seconds(config))
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise ProviderAPIError("پاسخ زیبال نامعتبر است.", status_code=status)
        result_code = _positive_integer(data.get("result"))
        if result_code is None:
            raise ProviderAPIError("کد نتیجه زیبال نامعتبر است.", status_code=status, response_data=data)
        return result_code, data

    def initiate(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        context: PaymentContext,
    ) -> InitiationResult:
        merchant = self._merchant_key(config)
        payload: dict[str, Any] = {
            "merchant": merchant,
            "amount": self.amount_in_rial(transaction.amount, transaction.currency),
            "callbackUrl": context.callback_url,
            "orderId": transaction.external_reference or transaction.tracking_code,
            "description": context.description or f"پرداخت {transaction.tracking_code}",
        }
        if context.payer_mobile:
            payload["mobile"] = context.payer_mobile

        result_code, data = self._post(ZIBAL_REQUEST_URL, payload, config)
        track_id = _positive_integer(data.get("trackId"))
        if result_code != 100 or track_id is None:
            message = _ZIBAL_ERRORS.get(result_code) or str(data.get("message") or "ایجاد تراکنش در زیبال ناموفق بود.")
            raise ProviderAPIError(message, provider_code=str(result_code or ""), response_data=data)

        track_id_str = str(track_id)
        return InitiationResult(
            flow=self.flow,
            payment_url=ZIBAL_START_URL.format(track_id=track_id_str),
            provider_reference=track_id_str,
            raw_response=data,
        )

    def parse_callback(self, request: Any) -> CallbackPayload:
        params = request.POST if request.method == "POST" and request.POST else request.GET
        track_id = str(params.get("trackId") or "").strip()
        status_code = str(params.get("status") or "").strip()
        is_cancelled = status_code == "3" and str(params.get("success") or "").strip() == "0"
        return CallbackPayload(
            provider_reference=track_id,
            is_cancelled=is_cancelled,
            status_code=status_code,
            raw_params={k: v for k, v in params.items()},
        )

    def validate_callback(self, *, transaction: Any, callback: CallbackPayload) -> None:
        track_id = _positive_integer(transaction.provider_reference)
        if track_id is None or _positive_integer(callback.provider_reference) != track_id:
            raise InvalidCallbackError("شناسه پیگیری زیبال با تراکنش مطابقت ندارد.")

    def verify(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        callback: CallbackPayload,
    ) -> VerificationResult:
        self.validate_callback(transaction=transaction, callback=callback)
        track_id = int(transaction.provider_reference)
        payload = {"merchant": self._merchant_key(config), "trackId": track_id}
        result_code, data = self._post(ZIBAL_VERIFY_URL, payload, config)
        if result_code not in (100, 201):
            message = _ZIBAL_ERRORS.get(result_code) or str(data.get("message") or "پرداخت توسط زیبال تایید نشد.")
            if result_code not in (202, 203):
                raise ProviderAPIError(message, provider_code=str(result_code), response_data=data)
            return VerificationResult(
                succeeded=False,
                response_code=str(result_code or ""),
                message=message,
                raw_response=data,
            )

        if result_code == 201:
            # Zibal can return only a message for payments verified earlier.
            inquiry_code, data = self._post(ZIBAL_INQUIRY_URL, payload, config)
            if inquiry_code != 100 or _positive_integer(data.get("status")) != 1:
                raise ProviderAPIError(
                    "استعلام زیبال، تایید پرداخت را مشخص نکرد.",
                    provider_code=str(inquiry_code),
                    response_data=data,
                )

        expected_rial = self.amount_in_rial(transaction.amount, transaction.currency)
        verified_amount = _positive_integer(data.get("amount"))
        if verified_amount is None:
            raise ProviderAPIError(
                "مبلغ تاییدشده در پاسخ زیبال موجود نیست یا نامعتبر است.",
                provider_code=str(result_code),
                response_data=data,
            )
        if verified_amount != expected_rial:
            return VerificationResult(
                succeeded=False,
                response_code="amount_mismatch",
                message="مبلغ تاییدشده در زیبال با مبلغ تراکنش مطابقت ندارد.",
                raw_response=data,
            )

        order_id = data.get("orderId")
        if order_id is not None and str(order_id) != (transaction.external_reference or transaction.tracking_code):
            return VerificationResult(
                succeeded=False,
                response_code="order_mismatch",
                message="شناسه سفارش در پاسخ زیبال با تراکنش مطابقت ندارد.",
                raw_response=data,
            )

        return VerificationResult(
            succeeded=True,
            ref_id=str(data.get("refNumber") or track_id),
            card_pan=str(data.get("cardNumber") or ""),
            response_code=str(result_code),
            message=str(data.get("message") or "پرداخت با موفقیت تایید شد."),
            already_verified=(result_code == 201),
            raw_response=data,
        )
