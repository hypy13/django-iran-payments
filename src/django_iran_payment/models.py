"""Core database models for django-iran-payment."""

from __future__ import annotations

import secrets
import uuid
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .conf import app_settings
from .fields import EncryptedJSONField
from .providers.registry import get_provider, get_provider_choices


def generate_tracking_code() -> str:
    """Generate a compact human-readable tracking code for a payment transaction."""
    return f"IPAY-{secrets.token_hex(6).upper()}"


def receipt_upload_path(instance: Any, filename: str) -> str:
    """Resolve upload directory dynamically from IRAN_PAYMENT['RECEIPT_UPLOAD_TO']."""
    prefix = timezone.now().strftime(str(app_settings.RECEIPT_UPLOAD_TO)).strip("/")
    ext = ""
    if "." in filename:
        ext = "." + filename.rsplit(".", 1)[-1].lower()[:10]
    return f"{prefix}/{uuid.uuid4().hex}{ext}"


class PaymentGatewayConfigQuerySet(models.QuerySet):
    def active(self) -> PaymentGatewayConfigQuerySet:
        return self.filter(is_active=True)

    def usable(self) -> list[PaymentGatewayConfig]:
        return [gateway for gateway in self.active().order_by("sort_order", "title") if gateway.is_usable()]


class PaymentGatewayConfig(models.Model):
    """Admin-configured payment gateway with database-encrypted secrets."""

    class PaymentType(models.TextChoices):
        DIRECT = "direct", "پرداخت آنلاین مستقیم"
        CARD_TO_CARD = "card_to_card", "کارت به کارت"
        INSTALLMENT = "installment", "پرداخت اقساطی"

    class Currency(models.TextChoices):
        IRT = "IRT", "تومان (IRT)"
        IRR = "IRR", "ریال (IRR)"

    provider = models.CharField(
        max_length=64,
        choices=get_provider_choices,
        verbose_name="ارائه‌دهنده",
    )
    slug = models.SlugField(
        max_length=64,
        unique=True,
        verbose_name="شناسه یکتا",
        help_text="شناسه پایدار برای ارجاع برنامه‌نویسی (مانند card-to-card، zibal، zarinpal).",
    )
    title = models.CharField(max_length=120, verbose_name="عنوان نمایشی")
    payment_type = models.CharField(
        max_length=32,
        choices=PaymentType.choices,
        default=PaymentType.DIRECT,
        verbose_name="نوع روش پرداخت",
    )
    is_active = models.BooleanField(default=False, db_index=True, verbose_name="فعال")
    is_default = models.BooleanField(default=False, verbose_name="پیش‌فرض")
    sort_order = models.PositiveSmallIntegerField(default=10, verbose_name="ترتیب نمایش")
    tax_rate_basis_points = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="کارمزد / مالیات (واحد پایه ۱/۱۰۰ درصد)",
        help_text="برای مثال ۱۰۰ برابر با ۱٪ و ۵۰ برابر با ۰.۵٪ است.",
    )
    min_amount = models.PositiveBigIntegerField(default=0, verbose_name="حداقل مبلغ")
    max_amount = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="حداکثر مبلغ")
    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        default=Currency.IRT,
        verbose_name="واحد پول پیش‌فرض",
    )
    public_settings = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="تنظیمات غیرمحرمانه",
    )
    encrypted_credentials = EncryptedJSONField(
        default=dict,
        blank=True,
        verbose_name="اعتبارنامه‌های رمزنگاری‌شده",
        help_text="در پایگاه داده به‌صورت رمزنگاری‌شده (MultiFernet) نگهداری می‌شود.",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")

    objects = PaymentGatewayConfigQuerySet.as_manager()

    class Meta:
        ordering = ("sort_order", "title")
        verbose_name = "پیکربندی درگاه پرداخت"
        verbose_name_plural = "پیکربندی درگاه‌های پرداخت"
        constraints = [
            models.UniqueConstraint(
                fields=("is_default",),
                condition=Q(is_default=True, is_active=True),
                name="iran_payment_single_active_default",
            ),
        ]

    def __str__(self) -> str:
        status = "فعال" if self.is_active else "غیرفعال"
        return f"{self.title} ({self.provider} - {status})"

    def get_provider(self):
        return get_provider(self.provider)

    def get_config(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if isinstance(self.public_settings, dict):
            merged.update(self.public_settings)
        if isinstance(self.encrypted_credentials, dict):
            merged.update(self.encrypted_credentials)
        return merged

    def set_config(self, merged_config: dict[str, Any]) -> None:
        provider = self.get_provider()
        if provider is None:
            self.public_settings = dict(merged_config)
            self.encrypted_credentials = {}
            return
        public, secrets_dict = provider.split_config(merged_config)
        self.public_settings = public
        self.encrypted_credentials = secrets_dict

    def is_configured(self) -> bool:
        provider = self.get_provider()
        if provider is None:
            return False
        return provider.is_configured(self.get_config())

    def is_usable(self) -> bool:
        provider = self.get_provider()
        if not self.is_active or provider is None:
            return False
        if self.payment_type not in provider.supported_types:
            return False
        return provider.is_configured(self.get_config())

    def supports_amount(self, amount: int) -> bool:
        if amount < self.min_amount:
            return False
        if self.max_amount is not None and amount > self.max_amount:
            return False
        return True

    def clean(self) -> None:
        super().clean()
        provider = self.get_provider()
        if provider is None:
            raise ValidationError({"provider": "ارائه‌دهنده انتخاب‌شده معتبر نیست."})
        if self.payment_type not in provider.supported_types:
            raise ValidationError({"payment_type": "این نوع پرداخت توسط ارائه‌دهنده انتخاب‌شده پشتیبانی نمی‌شود."})
        if self.max_amount is not None and self.max_amount < self.min_amount:
            raise ValidationError({"max_amount": "حداکثر مبلغ نمی‌تواند کمتر از حداقل مبلغ باشد."})
        cleaned = provider.validate_config(self.get_config(), require_complete=self.is_active)
        self.set_config(cleaned)


class PaymentTransactionQuerySet(models.QuerySet):
    def for_object(self, obj: models.Model) -> PaymentTransactionQuerySet:
        ct = ContentType.objects.get_for_model(obj, for_concrete_model=False)
        return self.filter(content_type=ct, object_id=str(obj.pk))

    def by_external_reference(self, reference: str) -> PaymentTransactionQuerySet:
        return self.filter(external_reference=str(reference))

    def succeeded(self) -> PaymentTransactionQuerySet:
        return self.filter(status=PaymentTransaction.Status.SUCCEEDED)

    def pending_review(self) -> PaymentTransactionQuerySet:
        return self.filter(status=PaymentTransaction.Status.UNDER_REVIEW)


class PaymentTransaction(models.Model):
    """Immutable-history payment transaction linked generically to any outer-project entity."""

    class Status(models.TextChoices):
        CREATED = "created", "ایجادشده"
        PENDING = "pending", "در انتظار پرداخت درگاه"
        AWAITING_RECEIPT = "awaiting_receipt", "در انتظار ارسال رسید"
        UNDER_REVIEW = "under_review", "در انتظار تأیید مدیر"
        SUCCEEDED = "succeeded", "موفق"
        FAILED = "failed", "ناموفق"
        CANCELLED = "cancelled", "لغوشده"
        EXPIRED = "expired", "منقضی‌شده"
        REFUNDED = "refunded", "مستردشده"

    TERMINAL_STATUSES = frozenset({
        Status.SUCCEEDED,
        Status.FAILED,
        Status.CANCELLED,
        Status.EXPIRED,
        Status.REFUNDED,
    })

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tracking_code = models.CharField(
        max_length=32,
        unique=True,
        default=generate_tracking_code,
        db_index=True,
        verbose_name="کد رهگیری داخلی",
    )
    gateway = models.ForeignKey(
        PaymentGatewayConfig,
        on_delete=models.PROTECT,
        related_name="transactions",
        verbose_name="درگاه پرداخت",
    )
    provider_code = models.CharField(max_length=64, db_index=True, verbose_name="کد ارائه‌دهنده")

    # Outer-project referenceability (loose coupling via GenericForeignKey + external reference)
    content_type = models.ForeignKey(
        ContentType,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="نوع موجودیت مرجع",
    )
    object_id = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="شناسه مرجع")
    payable_object = GenericForeignKey("content_type", "object_id")
    external_reference = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="شماره ارجاع خارجی",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="iran_payment_transactions",
        verbose_name="کاربر",
    )

    amount = models.PositiveBigIntegerField(verbose_name="مبلغ")
    tax_amount = models.PositiveBigIntegerField(default=0, verbose_name="کارمزد / مالیات")
    currency = models.CharField(
        max_length=3,
        choices=PaymentGatewayConfig.Currency.choices,
        default=PaymentGatewayConfig.Currency.IRT,
        verbose_name="واحد پول",
    )
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.CREATED,
        db_index=True,
        verbose_name="وضعیت",
    )

    provider_reference = models.CharField(
        max_length=160,
        blank=True,
        default="",
        db_index=True,
        verbose_name="شناسه پیگیری درگاه",
    )
    ref_id = models.CharField(
        max_length=160,
        blank=True,
        default="",
        db_index=True,
        verbose_name="کد مرجع تایید نهایی",
    )
    payer_card_pan = models.CharField(max_length=32, blank=True, default="", verbose_name="شماره کارت ماسک‌شده")
    response_code = models.CharField(max_length=80, blank=True, default="", verbose_name="کد پاسخ")
    failure_reason = models.CharField(max_length=500, blank=True, default="", verbose_name="شرح خطا")

    callback_url = models.URLField(max_length=500, blank=True, default="", verbose_name="نشانی بازگشت درگاه")
    checkout_url = models.URLField(max_length=500, blank=True, default="", verbose_name="نشانی صفحه پرداخت")
    return_url = models.URLField(max_length=500, blank=True, default="", verbose_name="نشانی بازگشت به پروژه")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="توضیحات")
    client_ip = models.GenericIPAddressField(null=True, blank=True, verbose_name="آی‌پی کاربر")
    metadata = models.JSONField(default=dict, blank=True, verbose_name="متادیتای غیرمحرمانه")

    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان انقضا")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان تکمیل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")

    objects = PaymentTransactionQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "تراکنش پرداخت"
        verbose_name_plural = "تاریخچه تراکنش‌های پرداخت"
        indexes = [
            models.Index(fields=("content_type", "object_id"), name="iran_pay_tx_target_idx"),
            models.Index(fields=("status", "created_at"), name="iran_pay_tx_status_idx"),
            models.Index(fields=("provider_code", "created_at"), name="iran_pay_tx_prov_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("provider_code", "provider_reference"),
                condition=~Q(provider_reference=""),
                name="iran_pay_unique_provider_ref",
            ),
        ]

    def __str__(self) -> str:
        ref = self.external_reference or self.tracking_code
        return f"{self.tracking_code} ({ref}) — {self.get_status_display()}"

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and timezone.now() >= self.expires_at and not self.is_terminal)


class PaymentTransactionEvent(models.Model):
    """Append-only audit trail recording every transition and provider interaction."""

    class EventType(models.TextChoices):
        INITIATED = "initiated", "آغاز تراکنش"
        INSTRUCTIONS_ISSUED = "instructions_issued", "صدور اطلاعات کارت‌به‌کارت"
        REDIRECTED = "redirected", "ارسال به درگاه"
        RECEIPT_SUBMITTED = "receipt_submitted", "ثبت رسید توسط خریدار"
        CALLBACK_RECEIVED = "callback_received", "دریافت بازگشت از درگاه"
        VERIFIED = "verified", "تایید پرداخت"
        ADMIN_APPROVED = "admin_approved", "تایید دستی مدیر"
        ADMIN_REJECTED = "admin_rejected", "رد دستی مدیر"
        FAILED = "failed", "خطای پرداخت"
        CANCELLED = "cancelled", "لغو پرداخت"
        EXPIRED = "expired", "انقضای مهلت پرداخت"
        REFUNDED = "refunded", "استرداد وجه"

    transaction = models.ForeignKey(
        PaymentTransaction,
        on_delete=models.CASCADE,
        related_name="events",
        verbose_name="تراکنش",
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices, verbose_name="نوع رویداد")
    previous_status = models.CharField(max_length=24, blank=True, default="", verbose_name="وضعیت قبلی")
    new_status = models.CharField(max_length=24, blank=True, default="", verbose_name="وضعیت جدید")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="عامل",
    )
    message = models.CharField(max_length=500, blank=True, default="", verbose_name="پیام")
    payload = models.JSONField(default=dict, blank=True, verbose_name="داده رویداد (پاک‌سازی‌شده)")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ("created_at", "id")
        verbose_name = "رویداد تراکنش"
        verbose_name_plural = "رویدادهای تراکنش"

    def __str__(self) -> str:
        return f"{self.transaction.tracking_code} — {self.get_event_type_display()}"


class CardToCardReceipt(models.Model):
    """Buyer-submitted bank transfer receipt awaiting manual staff verification."""

    class ReviewStatus(models.TextChoices):
        PENDING = "pending", "در انتظار بررسی"
        APPROVED = "approved", "تأییدشده"
        REJECTED = "rejected", "ردشده"

    transaction = models.ForeignKey(
        PaymentTransaction,
        on_delete=models.CASCADE,
        related_name="card_receipts",
        verbose_name="تراکنش",
    )
    payer_name = models.CharField(max_length=120, blank=True, default="", verbose_name="نام واریزکننده")
    payer_card_last4 = models.CharField(max_length=4, blank=True, default="", verbose_name="۴ رقم آخر کارت مبدا")
    reference_number = models.CharField(max_length=100, verbose_name="شماره پیگیری / ارجاع بانکی")
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان واریز")
    receipt_image = models.FileField(
        upload_to=receipt_upload_path,
        null=True,
        blank=True,
        verbose_name="تصویر رسید",
    )
    note = models.CharField(max_length=500, blank=True, default="", verbose_name="توضیحات خریدار")
    review_status = models.CharField(
        max_length=16,
        choices=ReviewStatus.choices,
        default=ReviewStatus.PENDING,
        db_index=True,
        verbose_name="وضعیت بررسی",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_iran_card_receipts",
        verbose_name="بررسی‌شده توسط",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان بررسی")
    review_note = models.CharField(max_length=500, blank=True, default="", verbose_name="یادداشت مدیر")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ارسال")

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "رسید کارت‌به‌کارت"
        verbose_name_plural = "رسیدهای کارت‌به‌کارت"

    def __str__(self) -> str:
        return f"رسید {self.reference_number} ({self.get_review_status_display()})"
