"""Zibal (زیبال) v1 online payment gateway provider."""

from __future__ import annotations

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

ZIBAL_REQUEST_URL = "https://gateway.zibal.ir/v1/request"
ZIBAL_VERIFY_URL = "https://gateway.zibal.ir/v1/verify"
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
            required=True,
            help_text="کد پذیرنده دریافتی از پنل زیبال. در حالت آزمایشی (Sandbox) می‌توانید مقدار «zibal» را وارد کنید.",
        ),
        ProviderField(
            name="sandbox",
            label="حالت آزمایشی (Sandbox)",
            field_type="bool",
            secret=False,
            required=False,
            default=False,
            help_text="در صورت فعال بودن، در صورت خالی بودن یا تست، از پذیرنده آزمایشی «zibal» استفاده می‌شود.",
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

    def _merchant_key(self, config: dict[str, Any]) -> str:
        cleaned = self.validate_config(config, require_complete=not bool(config.get("sandbox")))
        merchant = cleaned.get("merchant", "")
        if cleaned.get("sandbox") and not merchant:
            return "zibal"
        return merchant

    def is_configured(self, config: dict[str, Any]) -> bool:
        if config.get("sandbox"):
            return True
        return super().is_configured(config)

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

        _status, data = self._http_post(
            ZIBAL_REQUEST_URL,
            payload,
            timeout=self.timeout_seconds(config),
        )
        result_code = data.get("result")
        track_id = data.get("trackId")
        if result_code != 100 or not track_id:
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
        success_flag = str(params.get("success") or "").strip()
        status_code = str(params.get("status") or "").strip()
        is_cancelled = success_flag == "0" or status_code == "3"
        return CallbackPayload(
            provider_reference=track_id,
            is_cancelled=is_cancelled,
            status_code=status_code,
            raw_params={k: v for k, v in params.items()},
        )

    def verify(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        callback: CallbackPayload,
    ) -> VerificationResult:
        merchant = self._merchant_key(config)
        track_id = callback.provider_reference or transaction.provider_reference
        if not track_id:
            raise ProviderAPIError("شناسه پیگیری زیبال (trackId) برای تایید موجود نیست.")

        _status, data = self._http_post(
            ZIBAL_VERIFY_URL,
            {
                "merchant": merchant,
                "trackId": int(track_id) if str(track_id).isdigit() else track_id,
            },
            timeout=self.timeout_seconds(config),
        )
        result_code = data.get("result")
        if result_code not in (100, 201):
            message = _ZIBAL_ERRORS.get(result_code) or str(data.get("message") or "پرداخت توسط زیبال تایید نشد.")
            return VerificationResult(
                succeeded=False,
                response_code=str(result_code or ""),
                message=message,
                raw_response=data,
            )

        expected_rial = self.amount_in_rial(transaction.amount, transaction.currency)
        verified_amount = data.get("amount")
        if verified_amount is not None and int(verified_amount) != expected_rial:
            return VerificationResult(
                succeeded=False,
                response_code="amount_mismatch",
                message="مبلغ تاییدشده در زیبال با مبلغ تراکنش مطابقت ندارد.",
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
