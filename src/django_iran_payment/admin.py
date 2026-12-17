"""Django Admin registrations for gateway configuration, transaction history, and receipt review."""

from __future__ import annotations

from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html

from .crypto import mask_secret
from .exceptions import IranPaymentError
from .forms import PaymentGatewayConfigAdminForm
from .models import (
    CardToCardReceipt,
    PaymentGatewayConfig,
    PaymentTransaction,
    PaymentTransactionEvent,
)
from .services import PaymentService


@admin.action(description="فعال‌سازی درگاه‌های انتخاب‌شده")
def activate_gateways(modeladmin, request, queryset) -> None:
    activated = 0
    for gateway in queryset:
        gateway.is_active = True
        try:
            gateway.full_clean()
            gateway.save(update_fields=("is_active", "public_settings", "encrypted_credentials", "updated_at"))
            activated += 1
        except ValidationError as exc:
            modeladmin.message_user(
                request,
                f"فعال‌سازی «{gateway.title}» ممکن نیست: {exc}",
                level=messages.ERROR,
            )
    if activated:
        modeladmin.message_user(request, f"{activated} درگاه با موفقیت فعال شد.", level=messages.SUCCESS)


@admin.action(description="غیرفعال‌سازی درگاه‌های انتخاب‌شده")
def deactivate_gateways(modeladmin, request, queryset) -> None:
    count = queryset.update(is_active=False, is_default=False)
    modeladmin.message_user(request, f"{count} درگاه غیرفعال شد.", level=messages.INFO)


@admin.register(PaymentGatewayConfig)
class PaymentGatewayConfigAdmin(admin.ModelAdmin):
    form = PaymentGatewayConfigAdminForm
    list_display = (
        "title",
        "slug",
        "provider",
        "payment_type",
        "is_active",
        "is_default",
        "configured_badge",
        "sort_order",
        "updated_at",
    )
    list_display_links = ("title", "slug")
    list_filter = ("provider", "payment_type", "is_active", "is_default")
    search_fields = ("title", "slug", "provider")
    ordering = ("sort_order", "title")
    readonly_fields = ("masked_credentials_preview", "created_at", "updated_at")
    actions = (activate_gateways, deactivate_gateways)

    def get_form(self, request, obj=None, change=False, **kwargs):
        # Dynamic cfg_* fields are attached in PaymentGatewayConfigAdminForm.__init__(),
        # so modelform_factory must only validate declared model fields.
        if "fields" in kwargs and kwargs["fields"] is not None:
            model_fields = set(self.form.Meta.fields)
            kwargs["fields"] = [f for f in kwargs["fields"] if f in model_fields]
        else:
            kwargs["fields"] = self.form.Meta.fields
        return super().get_form(request, obj=obj, change=change, **kwargs)

    def get_fieldsets(self, request, obj=None):
        form_instance = self.form(instance=obj)
        dynamic_fields = tuple(form_instance.dynamic_field_names)

        fieldsets = [
            (
                "اطلاعات پایه درگاه",
                {
                    "fields": (
                        "provider",
                        "slug",
                        "title",
                        "payment_type",
                        "is_active",
                        "is_default",
                        "sort_order",
                    )
                },
            ),
            (
                "محدودیت‌ها و کارمزد",
                {
                    "fields": (
                        "currency",
                        "tax_rate_basis_points",
                        "min_amount",
                        "max_amount",
                    )
                },
            ),
        ]
        if dynamic_fields:
            fieldsets.append(
                (
                    "تنظیمات و کلیدهای امنیتی درگاه (ذخیره‌سازی رمزنگاری‌شده در پایگاه داده)",
                    {"fields": dynamic_fields},
                )
            )
        fieldsets.append(
            (
                "وضعیت رمزنگاری و زمان‌بندی",
                {
                    "fields": ("masked_credentials_preview", "created_at", "updated_at"),
                    "classes": ("collapse",),
                },
            )
        )
        return tuple(fieldsets)

    @admin.display(boolean=True, description="پیکربندی کامل")
    def configured_badge(self, obj: PaymentGatewayConfig) -> bool:
        return obj.is_configured()

    @admin.display(description="خلاصه اعتبارنامه‌های ذخیره‌شده")
    def masked_credentials_preview(self, obj: PaymentGatewayConfig) -> str:
        if not obj or not obj.pk:
            return "پس از ذخیره نمایش داده می‌شود."
        creds = obj.encrypted_credentials or {}
        if not creds:
            return "هیچ کلید محرمانه‌ای ثبت نشده است."
        lines = [f"{key}: {mask_secret(value) if value else '—'}" for key, value in creds.items()]
        return format_html("<pre style='margin:0'>{}</pre>", "\n".join(lines))

    def save_model(self, request, obj: PaymentGatewayConfig, form, change: bool) -> None:
        if obj.is_active and obj.is_default:
            PaymentGatewayConfig.objects.exclude(pk=obj.pk).update(is_default=False)
        super().save_model(request, obj, form, change)


class PaymentTransactionEventInline(admin.TabularInline):
    model = PaymentTransactionEvent
    extra = 0
    can_delete = False
    fields = ("created_at", "event_type", "previous_status", "new_status", "actor", "message", "payload")
    readonly_fields = fields
    ordering = ("created_at", "id")

    def has_add_permission(self, request, obj=None) -> bool:
        return False


class CardToCardReceiptInline(admin.TabularInline):
    model = CardToCardReceipt
    extra = 0
    can_delete = False
    fields = (
        "reference_number",
        "payer_card_last4",
        "payer_name",
        "paid_at",
        "receipt_image",
        "review_status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
    )
    readonly_fields = ("reference_number", "payer_card_last4", "payer_name", "paid_at", "receipt_image", "reviewed_by", "reviewed_at")
    ordering = ("-created_at",)

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.action(description="تأیید رسید کارت‌به‌کارت و ثبت پرداخت موفق")
def approve_transaction_receipt(modeladmin, request, queryset) -> None:
    approved = 0
    for tx in queryset:
        receipt = tx.card_receipts.filter(review_status=CardToCardReceipt.ReviewStatus.PENDING).order_by("-created_at").first()
        if receipt is None:
            modeladmin.message_user(
                request,
                f"تراکنش {tx.tracking_code} رسید در انتظار بررسی ندارد.",
                level=messages.WARNING,
            )
            continue
        try:
            PaymentService.approve_card_to_card_receipt(receipt, reviewer=request.user)
            approved += 1
        except IranPaymentError as exc:
            modeladmin.message_user(request, f"خطا برای {tx.tracking_code}: {exc}", level=messages.ERROR)
    if approved:
        modeladmin.message_user(request, f"{approved} تراکنش تأیید و موفق ثبت شد.", level=messages.SUCCESS)


@admin.action(description="رد رسید کارت‌به‌کارت")
def reject_transaction_receipt(modeladmin, request, queryset) -> None:
    rejected = 0
    for tx in queryset:
        receipt = tx.card_receipts.filter(review_status=CardToCardReceipt.ReviewStatus.PENDING).order_by("-created_at").first()
        if receipt is None:
            continue
        try:
            PaymentService.reject_card_to_card_receipt(receipt, reviewer=request.user, note="رد شده توسط مدیر")
            rejected += 1
        except IranPaymentError as exc:
            modeladmin.message_user(request, f"خطا برای {tx.tracking_code}: {exc}", level=messages.ERROR)
    if rejected:
        modeladmin.message_user(request, f"{rejected} رسید کارت‌به‌کارت رد شد.", level=messages.INFO)


@admin.register(PaymentTransaction)
class PaymentTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "tracking_code",
        "external_reference",
        "payable_object_link",
        "provider_code",
        "amount",
        "currency",
        "status",
        "ref_id",
        "created_at",
        "completed_at",
    )
    list_filter = ("status", "provider_code", "currency", "created_at")
    search_fields = ("tracking_code", "external_reference", "provider_reference", "ref_id", "object_id")
    list_select_related = ("gateway", "content_type", "owner")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    inlines = (CardToCardReceiptInline, PaymentTransactionEventInline)
    actions = (approve_transaction_receipt, reject_transaction_receipt)
    readonly_fields = tuple(field.name for field in PaymentTransaction._meta.fields) + ("payable_object_link",)
    fieldsets = (
        (
            "هویت و مرجع تراکنش",
            {
                "fields": (
                    "id",
                    "tracking_code",
                    "gateway",
                    "provider_code",
                    "external_reference",
                    "payable_object_link",
                    "owner",
                )
            },
        ),
        (
            "مبلغ و وضعیت",
            {
                "fields": (
                    "amount",
                    "tax_amount",
                    "currency",
                    "status",
                    "provider_reference",
                    "ref_id",
                    "payer_card_pan",
                )
            },
        ),
        (
            "پاسخ درگاه و نشانی‌ها",
            {
                "fields": (
                    "response_code",
                    "failure_reason",
                    "description",
                    "checkout_url",
                    "callback_url",
                    "return_url",
                    "client_ip",
                )
            },
        ),
        (
            "متادیتا و زمان‌بندی",
            {
                "fields": ("metadata", "expires_at", "completed_at", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="موجودیت مرجع در پروژه")
    def payable_object_link(self, obj: PaymentTransaction) -> str:
        if not obj or not obj.content_type_id or not obj.object_id:
            return "—"
        ct = obj.content_type
        label = f"{ct.app_label}.{ct.model} #{obj.object_id}"
        try:
            url = reverse(f"admin:{ct.app_label}_{ct.model}_change", args=[obj.object_id])
            return format_html('<a href="{}">{}</a>', url, label)
        except NoReverseMatch:
            return label

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.action(description="تأیید رسیدهای انتخاب‌شده")
def approve_receipts(modeladmin, request, queryset) -> None:
    approved = 0
    for receipt in queryset.select_related("transaction"):
        try:
            PaymentService.approve_card_to_card_receipt(receipt, reviewer=request.user)
            approved += 1
        except IranPaymentError as exc:
            modeladmin.message_user(request, f"خطا برای رسید {receipt.reference_number}: {exc}", level=messages.ERROR)
    if approved:
        modeladmin.message_user(request, f"{approved} رسید تأیید شد.", level=messages.SUCCESS)


@admin.action(description="رد رسیدهای انتخاب‌شده")
def reject_receipts(modeladmin, request, queryset) -> None:
    rejected = 0
    for receipt in queryset.select_related("transaction"):
        try:
            PaymentService.reject_card_to_card_receipt(receipt, reviewer=request.user, note="رد شده توسط مدیر")
            rejected += 1
        except IranPaymentError as exc:
            modeladmin.message_user(request, f"خطا برای رسید {receipt.reference_number}: {exc}", level=messages.ERROR)
    if rejected:
        modeladmin.message_user(request, f"{rejected} رسید رد شد.", level=messages.INFO)


@admin.register(CardToCardReceipt)
class CardToCardReceiptAdmin(admin.ModelAdmin):
    list_display = (
        "reference_number",
        "transaction",
        "payer_card_last4",
        "payer_name",
        "review_status",
        "created_at",
        "reviewed_at",
    )
    list_filter = ("review_status", "created_at")
    search_fields = ("reference_number", "payer_name", "transaction__tracking_code", "transaction__external_reference")
    list_select_related = ("transaction", "reviewed_by")
    readonly_fields = (
        "transaction",
        "payer_name",
        "payer_card_last4",
        "reference_number",
        "paid_at",
        "receipt_image",
        "note",
        "reviewed_by",
        "reviewed_at",
        "created_at",
    )
    actions = (approve_receipts, reject_receipts)

    def has_add_permission(self, request) -> bool:
        return False
