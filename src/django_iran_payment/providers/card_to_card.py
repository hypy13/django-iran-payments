"""Card-to-Card (کارت به کارت) offline bank transfer provider."""

from __future__ import annotations

from typing import Any

from .base import BasePaymentProvider, InitiationResult, PaymentContext, ProviderField
from .validators import format_card_number, validate_iran_card_number, validate_iran_iban


def _validate_positive_expiry(value: Any) -> int:
    minutes = int(value)
    if minutes < 5 or minutes > 43200:
        raise ValueError("مهلت واریز باید بین ۵ دقیقه تا ۳۰ روز (۴۳۲۰۰ دقیقه) باشد.")
    return minutes


class CardToCardProvider(BasePaymentProvider):
    """Active-by-default Card-to-Card provider with receipt verification."""

    code = "card_to_card"
    name = "Card to Card"
    default_title = "کارت به کارت"
    description = "انتقال وجه به شماره کارت بانکی و ثبت رسید جهت تأیید مدیر"
    flow = "manual_receipt"
    supported_types = frozenset({"card_to_card", "direct"})
    default_active = True
    default_sort_order = 1
    config_schema = (
        ProviderField(
            name="card_number",
            label="شماره کارت مقصد (۱۶ رقمی)",
            field_type="password",
            secret=True,
            required=True,
            help_text="شماره کارت ۱۶ رقمی که خریداران مبلغ سفارش را به آن واریز می‌کنند (به‌صورت رمزنگاری‌شده ذخیره می‌شود).",
            validator=validate_iran_card_number,
        ),
        ProviderField(
            name="iban",
            label="شماره شبا (اختیاری)",
            field_type="password",
            secret=True,
            required=False,
            help_text="شماره شبا با IR و ۲۴ رقم (به‌صورت رمزنگاری‌شده ذخیره می‌شود).",
            validator=validate_iran_iban,
        ),
        ProviderField(
            name="account_holder",
            label="نام صاحب کارت / حساب",
            field_type="text",
            secret=False,
            required=True,
            help_text="نام کامل صاحب کارت که در زمان واریز به خریدار نمایش داده می‌شود.",
        ),
        ProviderField(
            name="bank_name",
            label="نام بانک",
            field_type="text",
            secret=False,
            required=False,
            help_text="مثال: بانک ملت، بانک ملی، سامان",
        ),
        ProviderField(
            name="instructions",
            label="راهنمای پرداخت برای خریدار",
            field_type="textarea",
            secret=False,
            required=False,
            default="لطفاً مبلغ دقیق سفارش را به کارت زیر واریز کرده و شماره پیگیری و ۴ رقم آخر کارت خود را ثبت کنید.",
        ),
        ProviderField(
            name="require_receipt_image",
            label="الزامی بودن تصویر رسید",
            field_type="bool",
            secret=False,
            required=False,
            default=False,
        ),
        ProviderField(
            name="expiry_minutes",
            label="مهلت واریز (دقیقه)",
            field_type="int",
            secret=False,
            required=False,
            default=1440,
            validator=_validate_positive_expiry,
        ),
    )

    def get_public_details(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow": self.flow,
            "bankName": config.get("bank_name", ""),
            "requireReceiptImage": bool(config.get("require_receipt_image", False)),
            "expiryMinutes": int(config.get("expiry_minutes") or 1440),
        }

    def initiate(
        self,
        *,
        transaction: Any,
        config: dict[str, Any],
        context: PaymentContext,
    ) -> InitiationResult:
        cleaned = self.validate_config(config, require_complete=True)
        card_digits = cleaned["card_number"]
        instructions = {
            "cardNumber": card_digits,
            "formattedCardNumber": format_card_number(card_digits),
            "iban": cleaned.get("iban", ""),
            "accountHolder": cleaned["account_holder"],
            "bankName": cleaned.get("bank_name", ""),
            "instructions": cleaned.get("instructions", ""),
            "requireReceiptImage": bool(cleaned.get("require_receipt_image", False)),
            "expiryMinutes": int(cleaned.get("expiry_minutes") or 1440),
            "amount": int(transaction.amount),
            "currency": transaction.currency,
            "trackingCode": transaction.tracking_code,
        }
        return InitiationResult(
            flow=self.flow,
            payment_url="",
            provider_reference=transaction.tracking_code,
            instructions=instructions,
        )
