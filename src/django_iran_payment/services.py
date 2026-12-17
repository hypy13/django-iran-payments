"""Transactional payment orchestration service and audit logger."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from django.contrib.contenttypes.models import ContentType
from django.core import signing
from django.db import transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from .conf import app_settings
from .crypto import mask_card_number, sanitize_payload
from .exceptions import (
    InvalidCallbackError,
    IranPaymentError,
    PaymentStateError,
    ProviderConfigurationError,
)
from .models import (
    CardToCardReceipt,
    PaymentGatewayConfig,
    PaymentTransaction,
    PaymentTransactionEvent,
)
from .providers.base import InitiationResult, PaymentContext
from .providers.validators import normalize_digits
from .signals import (
    payment_cancelled,
    payment_failed,
    payment_initiated,
    payment_receipt_submitted,
    payment_refunded,
    payment_succeeded,
)

CALLBACK_STATE_SALT = "django_iran_payment.callback_state.v1"
TX_ACCESS_SALT = "django_iran_payment.tx_access.v1"


def _record_event(
    tx: PaymentTransaction,
    event_type: str,
    *,
    previous_status: str = "",
    new_status: str = "",
    actor: Any = None,
    message: str = "",
    payload: Any = None,
) -> PaymentTransactionEvent:
    return PaymentTransactionEvent.objects.create(
        transaction=tx,
        event_type=event_type,
        previous_status=previous_status,
        new_status=new_status or tx.status,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        message=str(message or "")[:500],
        payload=sanitize_payload(payload) if payload else {},
    )


class PaymentService:
    """High-level facade coordinating gateways, providers, transaction history, and signals."""

    @staticmethod
    def get_available_gateways(*, payment_type: str | None = None) -> list[PaymentGatewayConfig]:
        qs = PaymentGatewayConfig.objects.active().order_by("sort_order", "title")
        if payment_type:
            qs = qs.filter(payment_type=payment_type)
        return [gw for gw in qs if gw.is_usable()]

    @staticmethod
    def calculate_tax(gateway: PaymentGatewayConfig, base_amount: int) -> int:
        if gateway.tax_rate_basis_points <= 0 or base_amount <= 0:
            return 0
        return (int(base_amount) * gateway.tax_rate_basis_points + 9_999) // 10_000

    @staticmethod
    def create_access_token(tx: PaymentTransaction) -> str:
        return signing.dumps({"tx_id": str(tx.id)}, salt=TX_ACCESS_SALT, compress=True)

    @staticmethod
    def verify_access_token(token: str, tx_id: uuid.UUID | str) -> bool:
        if not token:
            return False
        try:
            payload = signing.loads(
                token,
                salt=TX_ACCESS_SALT,
                max_age=app_settings.CALLBACK_STATE_MAX_AGE,
            )
        except (signing.BadSignature, signing.SignatureExpired):
            return False
        return isinstance(payload, dict) and str(payload.get("tx_id")) == str(tx_id)

    @staticmethod
    def build_callback_url(tx: PaymentTransaction, *, request: Any = None) -> str:
        path = reverse("django_iran_payment:callback", kwargs={"transaction_id": tx.id})
        state = signing.dumps(
            {"tx_id": str(tx.id), "tracking_code": tx.tracking_code},
            salt=CALLBACK_STATE_SALT,
            compress=True,
        )
        base = str(app_settings.CALLBACK_BASE_URL or "").strip().rstrip("/")
        if base:
            url = f"{base}{path}"
        elif request is not None:
            url = request.build_absolute_uri(path)
        else:
            url = path
        return f"{url}?{urlencode({'state': state})}"

    @classmethod
    def get_card_to_card_instructions(cls, tx: PaymentTransaction) -> dict[str, Any] | None:
        if tx.provider_code != "card_to_card":
            return None
        provider = tx.gateway.get_provider()
        if provider is None:
            return None
        result = provider.initiate(
            transaction=tx,
            config=tx.gateway.get_config(),
            context=PaymentContext(callback_url=""),
        )
        return {
            **result.instructions,
            "expiresAt": tx.expires_at.isoformat() if tx.expires_at else None,
        }

    @classmethod
    def start_payment(
        cls,
        *,
        gateway: PaymentGatewayConfig,
        amount: int,
        payable_object: Any = None,
        external_reference: str = "",
        owner: Any = None,
        currency: str | None = None,
        tax_amount: int | None = None,
        description: str = "",
        return_url: str = "",
        payer_mobile: str = "",
        payer_email: str = "",
        payer_name: str = "",
        client_ip: str | None = None,
        metadata: dict[str, Any] | None = None,
        request: Any = None,
    ) -> tuple[PaymentTransaction, InitiationResult]:
        if not gateway.is_usable():
            raise ProviderConfigurationError("درگاه پرداخت انتخاب‌شده فعال یا به‌درستی پیکربندی نشده است.")
        int_amount = int(amount)
        if int_amount <= 0:
            raise PaymentStateError("مبلغ پرداخت باید بزرگ‌تر از صفر باشد.")
        if not gateway.supports_amount(int_amount):
            raise PaymentStateError("مبلغ تراکنش در محدوده مجاز این درگاه نیست.")

        provider = gateway.get_provider()
        if provider is None:
            raise ProviderConfigurationError("ارائه‌دهنده درگاه یافت نشد.")

        content_type = None
        object_id = ""
        if payable_object is not None:
            content_type = ContentType.objects.get_for_model(payable_object, for_concrete_model=False)
            object_id = str(payable_object.pk)

        resolved_currency = currency or gateway.currency or app_settings.DEFAULT_CURRENCY
        resolved_tax = cls.calculate_tax(gateway, int_amount) if tax_amount is None else int(tax_amount)

        with db_transaction.atomic():
            tx = PaymentTransaction.objects.create(
                gateway=gateway,
                provider_code=gateway.provider,
                content_type=content_type,
                object_id=object_id,
                external_reference=str(external_reference or ""),
                owner=owner if getattr(owner, "is_authenticated", False) else None,
                amount=int_amount,
                tax_amount=resolved_tax,
                currency=resolved_currency,
                status=PaymentTransaction.Status.CREATED,
                return_url=str(return_url or ""),
                description=str(description or "")[:255],
                client_ip=client_ip,
                metadata=sanitize_payload(metadata or {}),
            )
            tx.callback_url = cls.build_callback_url(tx, request=request)
            tx.save(update_fields=("callback_url", "updated_at"))
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.INITIATED,
                new_status=tx.status,
                actor=owner,
                message=f"آغاز تراکنش با درگاه {gateway.title}",
            )

        context = PaymentContext(
            callback_url=tx.callback_url,
            return_url=tx.return_url,
            description=tx.description,
            payer_mobile=payer_mobile,
            payer_email=payer_email,
            payer_name=payer_name,
            client_ip=client_ip or "",
        )

        try:
            config = gateway.get_config()
            result = provider.initiate(transaction=tx, config=config, context=context)
        except IranPaymentError as exc:
            with db_transaction.atomic():
                locked = PaymentTransaction.objects.select_for_update().get(pk=tx.pk)
                prev = locked.status
                locked.status = PaymentTransaction.Status.FAILED
                locked.failure_reason = str(exc)[:500]
                locked.completed_at = timezone.now()
                locked.save(update_fields=("status", "failure_reason", "completed_at", "updated_at"))
                _record_event(
                    locked,
                    PaymentTransactionEvent.EventType.FAILED,
                    previous_status=prev,
                    new_status=locked.status,
                    message=str(exc),
                )
                payment_failed.send(sender=cls, transaction=locked, reason=str(exc))
            raise

        with db_transaction.atomic():
            locked = PaymentTransaction.objects.select_for_update().get(pk=tx.pk)
            prev = locked.status
            locked.provider_reference = result.provider_reference[:160]
            locked.checkout_url = result.payment_url[:500]
            if result.flow == "manual_receipt":
                locked.status = PaymentTransaction.Status.AWAITING_RECEIPT
                expiry_minutes = int(result.instructions.get("expiryMinutes") or 1440)
                locked.expires_at = timezone.now() + timedelta(minutes=expiry_minutes)
                event_type = PaymentTransactionEvent.EventType.INSTRUCTIONS_ISSUED
                msg = "اطلاعات کارت‌به‌کارت برای خریدار صادر شد."
            else:
                locked.status = PaymentTransaction.Status.PENDING
                event_type = PaymentTransactionEvent.EventType.REDIRECTED
                msg = "لینک انتقال به درگاه بانکی صادر شد."
            locked.save(
                update_fields=(
                    "provider_reference",
                    "checkout_url",
                    "status",
                    "expires_at",
                    "updated_at",
                )
            )
            _record_event(
                locked,
                event_type,
                previous_status=prev,
                new_status=locked.status,
                message=msg,
                payload=result.raw_response,
            )
            payment_initiated.send(sender=cls, transaction=locked, initiation_result=result)
            tx = locked

        return tx, result

    @classmethod
    def handle_callback(cls, transaction_id: uuid.UUID | str, request: Any) -> PaymentTransaction:
        raw_state = request.GET.get("state") or request.POST.get("state")
        if not raw_state:
            raise InvalidCallbackError("پارامتر state در بازگشت از درگاه موجود نیست.")
        try:
            state = signing.loads(
                raw_state,
                salt=CALLBACK_STATE_SALT,
                max_age=app_settings.CALLBACK_STATE_MAX_AGE,
            )
        except (signing.BadSignature, signing.SignatureExpired) as exc:
            raise InvalidCallbackError("امضای بازگشت از درگاه نامعتبر یا منقضی شده است.") from exc

        if not isinstance(state, dict) or str(state.get("tx_id")) != str(transaction_id):
            raise InvalidCallbackError("شناسه تراکنش با state مطابقت ندارد.")

        with db_transaction.atomic():
            try:
                tx = (
                    PaymentTransaction.objects.select_for_update()
                    .select_related("gateway")
                    .get(pk=transaction_id)
                )
            except PaymentTransaction.DoesNotExist as exc:
                raise InvalidCallbackError("تراکنش موردنظر یافت نشد.") from exc

            if tx.is_terminal:
                return tx

            provider = tx.gateway.get_provider()
            if provider is None:
                raise ProviderConfigurationError("ارائه‌دهنده تراکنش یافت نشد.")

            callback = provider.parse_callback(request)
            provider.validate_callback(transaction=tx, callback=callback)
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.CALLBACK_RECEIVED,
                previous_status=tx.status,
                new_status=tx.status,
                message="درخواست بازگشت از درگاه دریافت شد.",
                payload=callback.raw_params,
            )

            prev = tx.status
            if callback.is_cancelled:
                tx.status = PaymentTransaction.Status.CANCELLED
                tx.response_code = callback.status_code[:80]
                tx.failure_reason = "پرداخت توسط کاربر در درگاه لغو شد."
                tx.completed_at = timezone.now()
                tx.save(update_fields=("status", "response_code", "failure_reason", "completed_at", "updated_at"))
                _record_event(
                    tx,
                    PaymentTransactionEvent.EventType.CANCELLED,
                    previous_status=prev,
                    new_status=tx.status,
                    message=tx.failure_reason,
                )
                payment_cancelled.send(sender=cls, transaction=tx)
                return tx

            config = tx.gateway.get_config()
            try:
                verification = provider.verify(transaction=tx, config=config, callback=callback)
            except IranPaymentError as exc:
                tx.failure_reason = str(exc)[:500]
                tx.save(update_fields=("failure_reason", "updated_at"))
                _record_event(
                    tx,
                    PaymentTransactionEvent.EventType.FAILED,
                    previous_status=prev,
                    new_status=tx.status,
                    message=f"خطا در ارتباط تایید با درگاه: {exc}",
                )
                raise

            if not verification.succeeded:
                tx.status = PaymentTransaction.Status.FAILED
                tx.response_code = verification.response_code[:80]
                tx.failure_reason = (verification.message or "پرداخت تایید نشد.")[:500]
                tx.completed_at = timezone.now()
                tx.save(update_fields=("status", "response_code", "failure_reason", "completed_at", "updated_at"))
                _record_event(
                    tx,
                    PaymentTransactionEvent.EventType.FAILED,
                    previous_status=prev,
                    new_status=tx.status,
                    message=tx.failure_reason,
                    payload=verification.raw_response,
                )
                payment_failed.send(sender=cls, transaction=tx, reason=tx.failure_reason)
                return tx

            settlement = provider.settle(transaction=tx, config=config)
            if not settlement.succeeded:
                tx.failure_reason = (settlement.message or "نهایی‌سازی تراکنش در انتظار بررسی است.")[:500]
                tx.save(update_fields=("failure_reason", "updated_at"))
                return tx

            tx.status = PaymentTransaction.Status.SUCCEEDED
            tx.ref_id = (settlement.ref_id or verification.ref_id)[:160]
            tx.payer_card_pan = mask_card_number(verification.card_pan) if verification.card_pan else ""
            tx.response_code = verification.response_code[:80]
            tx.failure_reason = ""
            tx.completed_at = timezone.now()
            tx.save(
                update_fields=(
                    "status",
                    "ref_id",
                    "payer_card_pan",
                    "response_code",
                    "failure_reason",
                    "completed_at",
                    "updated_at",
                )
            )
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.VERIFIED,
                previous_status=prev,
                new_status=tx.status,
                message=verification.message or "پرداخت با موفقیت تایید شد.",
                payload=verification.raw_response,
            )
            payment_succeeded.send(sender=cls, transaction=tx)
            return tx

    @classmethod
    def submit_card_to_card_receipt(
        cls,
        transaction: PaymentTransaction,
        *,
        reference_number: str,
        payer_card_last4: str = "",
        payer_name: str = "",
        paid_at: Any = None,
        receipt_image: Any = None,
        note: str = "",
        actor: Any = None,
    ) -> CardToCardReceipt:
        ref_clean = normalize_digits(reference_number).strip()
        if not ref_clean:
            raise PaymentStateError("شماره پیگیری یا ارجاع بانکی الزامی است.")

        last4_clean = normalize_digits(payer_card_last4).strip()
        if last4_clean and not re.fullmatch(r"\d{4}", last4_clean):
            raise PaymentStateError("۴ رقم آخر کارت مبدا باید دقیقاً ۴ رقم باشد.")

        with db_transaction.atomic():
            tx = PaymentTransaction.objects.select_for_update().select_related("gateway").get(pk=transaction.pk)
            if tx.provider_code != "card_to_card":
                raise PaymentStateError("ثبت رسید فقط برای تراکنش‌های کارت‌به‌کارت مجاز است.")
            if tx.is_expired:
                prev = tx.status
                tx.status = PaymentTransaction.Status.EXPIRED
                tx.completed_at = timezone.now()
                tx.save(update_fields=("status", "completed_at", "updated_at"))
                _record_event(
                    tx,
                    PaymentTransactionEvent.EventType.EXPIRED,
                    previous_status=prev,
                    new_status=tx.status,
                    message="مهلت واریز کارت‌به‌کارت به پایان رسیده است.",
                )
                raise PaymentStateError("مهلت واریز برای این تراکنش به پایان رسیده است.")
            if tx.status not in (
                PaymentTransaction.Status.AWAITING_RECEIPT,
                PaymentTransaction.Status.UNDER_REVIEW,
            ):
                raise PaymentStateError("در وضعیت فعلی تراکنش امکان ثبت رسید وجود ندارد.")

            config = tx.gateway.get_config()
            if config.get("require_receipt_image") and receipt_image is None:
                raise PaymentStateError("بارگذاری تصویر رسید بانکی برای این روش پرداخت الزامی است.")

            receipt = CardToCardReceipt.objects.create(
                transaction=tx,
                payer_name=str(payer_name or "")[:120],
                payer_card_last4=last4_clean,
                reference_number=ref_clean[:100],
                paid_at=paid_at,
                receipt_image=receipt_image,
                note=str(note or "")[:500],
                review_status=CardToCardReceipt.ReviewStatus.PENDING,
            )

            prev = tx.status
            tx.status = PaymentTransaction.Status.UNDER_REVIEW
            if last4_clean:
                tx.payer_card_pan = f"****-****-****-{last4_clean}"
            tx.save(update_fields=("status", "payer_card_pan", "updated_at"))
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.RECEIPT_SUBMITTED,
                previous_status=prev,
                new_status=tx.status,
                actor=actor,
                message=f"رسید با کد پیگیری {receipt.reference_number} ثبت شد.",
                payload={"reference_number": receipt.reference_number, "payer_card_last4": last4_clean},
            )
            payment_receipt_submitted.send(sender=cls, transaction=tx, receipt=receipt)
            return receipt

    @classmethod
    def approve_card_to_card_receipt(
        cls,
        receipt: CardToCardReceipt,
        *,
        reviewer: Any = None,
        note: str = "",
    ) -> PaymentTransaction:
        with db_transaction.atomic():
            locked_receipt = CardToCardReceipt.objects.select_for_update().get(pk=receipt.pk)
            tx = PaymentTransaction.objects.select_for_update().get(pk=locked_receipt.transaction_id)

            if tx.is_terminal:
                raise PaymentStateError("این تراکنش قبلاً در وضعیت نهایی قرار گرفته است.")
            if locked_receipt.review_status == CardToCardReceipt.ReviewStatus.APPROVED:
                raise PaymentStateError("این رسید قبلاً تأیید شده است.")

            now = timezone.now()
            reviewer_user = reviewer if getattr(reviewer, "is_authenticated", False) else None
            locked_receipt.review_status = CardToCardReceipt.ReviewStatus.APPROVED
            locked_receipt.reviewed_by = reviewer_user
            locked_receipt.reviewed_at = now
            locked_receipt.review_note = str(note or "")[:500]
            locked_receipt.save(update_fields=("review_status", "reviewed_by", "reviewed_at", "review_note"))

            # Mark any older pending receipts on the same transaction as rejected/superseded.
            tx.card_receipts.exclude(pk=locked_receipt.pk).filter(
                review_status=CardToCardReceipt.ReviewStatus.PENDING
            ).update(
                review_status=CardToCardReceipt.ReviewStatus.REJECTED,
                reviewed_by=reviewer_user,
                reviewed_at=now,
                review_note="رسید دیگری تأیید شد.",
            )

            prev = tx.status
            tx.status = PaymentTransaction.Status.SUCCEEDED
            tx.ref_id = locked_receipt.reference_number[:160]
            if locked_receipt.payer_card_last4 and not tx.payer_card_pan:
                tx.payer_card_pan = f"****-****-****-{locked_receipt.payer_card_last4}"
            tx.response_code = "manual_approved"
            tx.failure_reason = ""
            tx.completed_at = now
            tx.save(
                update_fields=(
                    "status",
                    "ref_id",
                    "payer_card_pan",
                    "response_code",
                    "failure_reason",
                    "completed_at",
                    "updated_at",
                )
            )
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.ADMIN_APPROVED,
                previous_status=prev,
                new_status=tx.status,
                actor=reviewer_user,
                message=note or f"رسید {locked_receipt.reference_number} توسط مدیر تأیید شد.",
                payload={"receipt_id": locked_receipt.pk, "reference_number": locked_receipt.reference_number},
            )
            payment_succeeded.send(sender=cls, transaction=tx)
            return tx

    @classmethod
    def reject_card_to_card_receipt(
        cls,
        receipt: CardToCardReceipt,
        *,
        reviewer: Any = None,
        note: str = "",
        mark_failed: bool | None = None,
    ) -> PaymentTransaction:
        with db_transaction.atomic():
            locked_receipt = CardToCardReceipt.objects.select_for_update().get(pk=receipt.pk)
            tx = PaymentTransaction.objects.select_for_update().get(pk=locked_receipt.transaction_id)

            if tx.is_terminal:
                raise PaymentStateError("این تراکنش قبلاً نهایی شده است.")
            if locked_receipt.review_status != CardToCardReceipt.ReviewStatus.PENDING:
                raise PaymentStateError("فقط رسیدهای در انتظار بررسی قابل رد کردن هستند.")

            now = timezone.now()
            reviewer_user = reviewer if getattr(reviewer, "is_authenticated", False) else None
            reason = str(note or "رسید واریز توسط مدیر تأیید نشد.")[:500]

            locked_receipt.review_status = CardToCardReceipt.ReviewStatus.REJECTED
            locked_receipt.reviewed_by = reviewer_user
            locked_receipt.reviewed_at = now
            locked_receipt.review_note = reason
            locked_receipt.save(update_fields=("review_status", "reviewed_by", "reviewed_at", "review_note"))

            should_fail = app_settings.REJECT_MOVES_TO_FAILED if mark_failed is None else bool(mark_failed)
            prev = tx.status
            if should_fail:
                tx.status = PaymentTransaction.Status.FAILED
                tx.failure_reason = reason
                tx.completed_at = now
                tx.save(update_fields=("status", "failure_reason", "completed_at", "updated_at"))
                _record_event(
                    tx,
                    PaymentTransactionEvent.EventType.ADMIN_REJECTED,
                    previous_status=prev,
                    new_status=tx.status,
                    actor=reviewer_user,
                    message=reason,
                    payload={"receipt_id": locked_receipt.pk},
                )
                payment_failed.send(sender=cls, transaction=tx, reason=reason)
                return tx

            has_other_pending = tx.card_receipts.filter(
                review_status=CardToCardReceipt.ReviewStatus.PENDING
            ).exists()
            tx.status = (
                PaymentTransaction.Status.UNDER_REVIEW
                if has_other_pending
                else PaymentTransaction.Status.AWAITING_RECEIPT
            )
            tx.failure_reason = reason
            tx.save(update_fields=("status", "failure_reason", "updated_at"))
            _record_event(
                tx,
                PaymentTransactionEvent.EventType.ADMIN_REJECTED,
                previous_status=prev,
                new_status=tx.status,
                actor=reviewer_user,
                message=reason,
                payload={"receipt_id": locked_receipt.pk},
            )
            return tx

    @classmethod
    def refund_transaction(cls, tx: PaymentTransaction, *, amount: int | None = None, actor: Any = None) -> PaymentTransaction:
        with db_transaction.atomic():
            locked = PaymentTransaction.objects.select_for_update().select_related("gateway").get(pk=tx.pk)
            if locked.status != PaymentTransaction.Status.SUCCEEDED:
                raise PaymentStateError("فقط تراکنش‌های موفق قابل استرداد هستند.")
            provider = locked.gateway.get_provider()
            if provider is None:
                raise ProviderConfigurationError("ارائه‌دهنده تراکنش یافت نشد.")
            refund_result = provider.refund(transaction=locked, config=locked.gateway.get_config(), amount=amount)
            if not refund_result.succeeded:
                raise PaymentStateError(refund_result.message or "استرداد وجه توسط درگاه انجام نشد.")
            prev = locked.status
            locked.status = PaymentTransaction.Status.REFUNDED
            locked.save(update_fields=("status", "updated_at"))
            _record_event(
                locked,
                PaymentTransactionEvent.EventType.REFUNDED,
                previous_status=prev,
                new_status=locked.status,
                actor=actor,
                message=refund_result.message or "تراکنش مسترد شد.",
                payload=refund_result.raw_response,
            )
            payment_refunded.send(sender=cls, transaction=locked, refund_result=refund_result)
            return locked
