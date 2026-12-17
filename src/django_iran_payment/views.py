"""Framework-agnostic Django JSON & callback views for django-iran-payment."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponseRedirect, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .conf import app_settings
from .exceptions import InvalidCallbackError, IranPaymentError
from .models import PaymentTransaction
from .services import PaymentService


def _resolve_return_url(tx: PaymentTransaction, request: HttpRequest) -> str:
    resolver = app_settings.RETURN_URL_RESOLVER
    if callable(resolver):
        resolved = resolver(tx, request)
        if resolved:
            return resolved
    if tx.return_url:
        separator = "&" if "?" in tx.return_url else "?"
        return f"{tx.return_url}{separator}{urlencode({'tracking_code': tx.tracking_code, 'status': tx.status})}"
    fallback = (
        app_settings.SUCCESS_REDIRECT_URL
        if tx.status == PaymentTransaction.Status.SUCCEEDED
        else app_settings.FAILURE_REDIRECT_URL
    )
    separator = "&" if "?" in fallback else "?"
    return f"{fallback}{separator}{urlencode({'tracking_code': tx.tracking_code, 'status': tx.status})}"


def _authorize_transaction(request: HttpRequest, tx: PaymentTransaction) -> bool:
    if request.user.is_authenticated and (request.user.is_staff or tx.owner_id == request.user.pk):
        return True
    if not app_settings.ALLOW_PUBLIC_RECEIPT_UPLOAD:
        return False
    token = request.headers.get("X-Payment-Access-Token", "") or request.GET.get("access_token", "")
    if not token and request.content_type == "application/json":
        try:
            body = json.loads(request.body.decode("utf-8"))
            if isinstance(body, dict):
                token = str(body.get("accessToken") or body.get("access_token") or "")
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
    elif not token:
        token = str(request.POST.get("access_token") or request.POST.get("accessToken") or "")
    return PaymentService.verify_access_token(token, tx.id)


@require_GET
def gateway_list_view(request: HttpRequest) -> JsonResponse:
    """Return active, properly configured payment gateways without exposing secrets."""
    gateways = PaymentService.get_available_gateways()
    items = []
    for gw in gateways:
        provider = gw.get_provider()
        items.append(
            {
                "id": gw.pk,
                "slug": gw.slug,
                "provider": gw.provider,
                "title": gw.title,
                "paymentType": gw.payment_type,
                "flow": provider.flow if provider else "redirect",
                "isDefault": gw.is_default,
                "sortOrder": gw.sort_order,
                "taxRateBasisPoints": gw.tax_rate_basis_points,
                "currency": gw.currency,
                "minAmount": gw.min_amount,
                "maxAmount": gw.max_amount,
                "details": provider.get_public_details(gw.get_config()) if provider else {},
            }
        )
    return JsonResponse({"items": items})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def payment_callback_view(request: HttpRequest, transaction_id: Any) -> JsonResponse | HttpResponseRedirect:
    """Handle external payment gateway callback and redirect back to the host project."""
    try:
        tx = PaymentService.handle_callback(transaction_id, request)
    except InvalidCallbackError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)
    except IranPaymentError as exc:
        return JsonResponse({"detail": str(exc)}, status=502)

    return HttpResponseRedirect(_resolve_return_url(tx, request))


@require_GET
def transaction_detail_view(request: HttpRequest, transaction_id: Any) -> JsonResponse:
    """Return safe status, event timeline, and active Card-to-Card instructions."""
    tx = PaymentTransaction.objects.select_related("gateway").filter(pk=transaction_id).first()
    if tx is None or not _authorize_transaction(request, tx):
        return JsonResponse({"detail": "تراکنش یافت نشد."}, status=404)

    instructions = None
    if tx.provider_code == "card_to_card" and tx.status in (
        PaymentTransaction.Status.AWAITING_RECEIPT,
        PaymentTransaction.Status.UNDER_REVIEW,
    ):
        instructions = PaymentService.get_card_to_card_instructions(tx)

    latest_receipt = tx.card_receipts.order_by("-created_at").first()
    return JsonResponse(
        {
            "id": str(tx.id),
            "trackingCode": tx.tracking_code,
            "externalReference": tx.external_reference,
            "provider": tx.provider_code,
            "gatewayTitle": tx.gateway.title,
            "amount": tx.amount,
            "taxAmount": tx.tax_amount,
            "currency": tx.currency,
            "status": tx.status,
            "refId": tx.ref_id,
            "failureReason": tx.failure_reason,
            "cardToCard": instructions,
            "latestReceipt": (
                {
                    "referenceNumber": latest_receipt.reference_number,
                    "payerCardLast4": latest_receipt.payer_card_last4,
                    "reviewStatus": latest_receipt.review_status,
                    "reviewNote": latest_receipt.review_note,
                    "createdAt": latest_receipt.created_at.isoformat(),
                }
                if latest_receipt
                else None
            ),
            "createdAt": tx.created_at.isoformat(),
            "completedAt": tx.completed_at.isoformat() if tx.completed_at else None,
        }
    )


@require_http_methods(["POST"])
def submit_card_receipt_view(request: HttpRequest, transaction_id: Any) -> JsonResponse:
    """Accept buyer transfer receipt details for a Card-to-Card transaction."""
    tx = PaymentTransaction.objects.select_related("gateway").filter(pk=transaction_id).first()
    if tx is None or not _authorize_transaction(request, tx):
        return JsonResponse({"detail": "تراکنش یافت نشد."}, status=404)

    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse({"detail": "قالب JSON درخواست نامعتبر است."}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"detail": "بدنه درخواست نامعتبر است."}, status=400)
        receipt_image = None
    else:
        data = request.POST
        receipt_image = request.FILES.get("receiptImage") or request.FILES.get("receipt_image")

    reference_number = str(data.get("referenceNumber") or data.get("reference_number") or "")
    payer_card_last4 = str(data.get("payerCardLast4") or data.get("payer_card_last4") or "")
    payer_name = str(data.get("payerName") or data.get("payer_name") or "")
    note = str(data.get("note") or "")

    try:
        receipt = PaymentService.submit_card_to_card_receipt(
            tx,
            reference_number=reference_number,
            payer_card_last4=payer_card_last4,
            payer_name=payer_name,
            receipt_image=receipt_image,
            note=note,
            actor=request.user,
        )
    except IranPaymentError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)

    tx.refresh_from_db()
    return JsonResponse(
        {
            "transactionId": str(tx.id),
            "status": tx.status,
            "receipt": {
                "id": receipt.pk,
                "referenceNumber": receipt.reference_number,
                "payerCardLast4": receipt.payer_card_last4,
                "reviewStatus": receipt.review_status,
                "createdAt": receipt.created_at.isoformat(),
            },
            "detail": "رسید پرداخت ثبت شد و در انتظار تأیید مدیر است.",
        },
        status=201,
    )
