"""Tests for transaction history, outer-project GenericForeignKey referenceability, signals, and views."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from django_iran_payment.models import (
    CardToCardReceipt,
    PaymentGatewayConfig,
    PaymentTransaction,
    PaymentTransactionEvent,
)
from django_iran_payment.providers.base import InitiationResult, VerificationResult
from django_iran_payment.services import PaymentService
from django_iran_payment.signals import payment_cancelled, payment_failed, payment_receipt_submitted, payment_succeeded
from tests.models import SampleOrder, SampleUUIDInvoice


class PaymentLifecycleAndReferenceabilityTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff = get_user_model().objects.create_user(username="staff", password="pw", is_staff=True)
        self.buyer = get_user_model().objects.create_user(username="buyer", password="pw")

        self.c2c = PaymentGatewayConfig.objects.get(slug="card-to-card")
        self.c2c.set_config(
            {
                "card_number": "6037997000000019",
                "account_holder": "فروشگاه تست",
                "bank_name": "بانک ملی",
                "instructions": "لطفاً واریز کنید.",
                "require_receipt_image": False,
                "expiry_minutes": 1440,
            }
        )
        self.c2c.save()

    def test_outer_models_with_int_and_uuid_pks_link_and_query_cleanly(self):
        order = SampleOrder.objects.create(order_number="ORD-1001", amount=350_000)
        invoice = SampleUUIDInvoice.objects.create(invoice_code="INV-900", total=700_000)

        tx_order, _ = PaymentService.start_payment(
            gateway=self.c2c,
            amount=order.amount,
            payable_object=order,
            external_reference=order.order_number,
            owner=self.buyer,
        )
        tx_invoice, _ = PaymentService.start_payment(
            gateway=self.c2c,
            amount=invoice.total,
            payable_object=invoice,
            external_reference=invoice.invoice_code,
        )

        self.assertEqual(tx_order.payable_object, order)
        self.assertEqual(tx_invoice.payable_object, invoice)
        self.assertEqual(order.latest_payment_transaction.pk, tx_order.pk)
        self.assertFalse(order.has_succeeded_payment)
        self.assertEqual(list(PaymentTransaction.objects.for_object(invoice)), [tx_invoice])
        self.assertEqual(list(PaymentTransaction.objects.by_external_reference("ORD-1001")), [tx_order])

    def test_card_to_card_full_flow_with_reject_resubmit_approve_and_signals(self):
        order = SampleOrder.objects.create(order_number="ORD-C2C-1", amount=420_000)
        seen_signals = []

        def on_receipt(sender, transaction, receipt, **kwargs):
            seen_signals.append(("receipt", transaction.pk, receipt.reference_number))

        def on_success(sender, transaction, **kwargs):
            seen_signals.append(("succeeded", transaction.pk))
            obj = transaction.payable_object
            if isinstance(obj, SampleOrder):
                obj.is_paid = True
                obj.save(update_fields=["is_paid"])

        payment_receipt_submitted.connect(on_receipt)
        payment_succeeded.connect(on_success)
        self.addCleanup(payment_receipt_submitted.disconnect, on_receipt)
        self.addCleanup(payment_succeeded.disconnect, on_success)

        tx, init = PaymentService.start_payment(
            gateway=self.c2c,
            amount=order.amount,
            payable_object=order,
            external_reference=order.order_number,
            owner=self.buyer,
        )
        self.assertEqual(init.flow, "manual_receipt")
        self.assertEqual(tx.status, PaymentTransaction.Status.AWAITING_RECEIPT)

        # Public gateway list exposes only active & configured gateways, with no secrets
        gw_resp = self.client.get(reverse("django_iran_payment:gateway-list"))
        self.assertEqual(gw_resp.status_code, 200)
        items = gw_resp.json()["items"]
        self.assertEqual([item["slug"] for item in items], ["card-to-card"])
        self.assertNotIn("6037997000000014", str(gw_resp.content))

        # Buyer submits receipt via HTTP endpoint using signed access token
        token = PaymentService.create_access_token(tx)
        receipt_url = reverse("django_iran_payment:submit-card-receipt", kwargs={"transaction_id": tx.id})
        resp = self.client.post(
            receipt_url,
            data={"referenceNumber": "۱۲۳۴۵۶", "payerCardLast4": "۹۸۷۶", "payerName": "علی رضایی"},
            content_type="application/json",
            HTTP_X_PAYMENT_ACCESS_TOKEN=token,
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.UNDER_REVIEW)
        self.assertEqual(tx.payer_card_pan, "****-****-****-9876")

        # Staff rejects first receipt -> returns to awaiting_receipt
        first_receipt = tx.card_receipts.get()
        PaymentService.reject_card_to_card_receipt(first_receipt, reviewer=self.staff, note="کد پیگیری اشتباه")
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.AWAITING_RECEIPT)

        # Buyer resubmits valid receipt -> staff approves -> signal updates SampleOrder
        second_receipt = PaymentService.submit_card_to_card_receipt(
            tx, reference_number="998877", payer_card_last4="9876", actor=self.buyer
        )
        PaymentService.approve_card_to_card_receipt(second_receipt, reviewer=self.staff, note="تایید شد")

        tx.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.SUCCEEDED)
        self.assertEqual(tx.ref_id, "998877")
        self.assertTrue(order.is_paid)
        self.assertTrue(order.has_succeeded_payment)

        # Verify immutable audit event sequence
        event_types = list(tx.events.values_list("event_type", flat=True))
        self.assertEqual(
            event_types,
            [
                PaymentTransactionEvent.EventType.INITIATED,
                PaymentTransactionEvent.EventType.INSTRUCTIONS_ISSUED,
                PaymentTransactionEvent.EventType.RECEIPT_SUBMITTED,
                PaymentTransactionEvent.EventType.ADMIN_REJECTED,
                PaymentTransactionEvent.EventType.RECEIPT_SUBMITTED,
                PaymentTransactionEvent.EventType.ADMIN_APPROVED,
            ],
        )
        self.assertEqual(seen_signals[-1], ("succeeded", tx.pk))

    def test_redirect_callback_verification_and_cancel_signals(self):
        zibal = PaymentGatewayConfig.objects.get(slug="zibal")
        zibal.is_active = True
        zibal.set_config({"merchant": "zibal", "sandbox": True})
        zibal.save()

        order = SampleOrder.objects.create(order_number="ORD-ZB-1", amount=150_000)
        events = []
        payment_succeeded.connect(lambda sender, transaction, **kw: events.append(("ok", transaction.pk)), weak=False)
        payment_cancelled.connect(lambda sender, transaction, **kw: events.append(("cancel", transaction.pk)), weak=False)
        payment_failed.connect(lambda sender, transaction, reason, **kw: events.append(("fail", transaction.pk)), weak=False)

        with patch(
            "django_iran_payment.providers.zibal.ZibalProvider.initiate",
            return_value=InitiationResult(
                flow="redirect",
                payment_url="https://gateway.zibal.ir/start/12345",
                provider_reference="12345",
            ),
        ):
            tx, _ = PaymentService.start_payment(
                gateway=zibal,
                amount=order.amount,
                payable_object=order,
                external_reference=order.order_number,
            )

        state = parse_qs(urlsplit(tx.callback_url).query)["state"][0]
        cb_url = reverse("django_iran_payment:callback", kwargs={"transaction_id": tx.id})

        resp = self.client.get(cb_url, {"state": state, "trackId": "12346", "success": "0", "status": "3"})
        self.assertEqual(resp.status_code, 400)
        tx.refresh_from_db()
        self.assertFalse(tx.is_terminal)

        with patch.object(
            type(zibal.get_provider()), "_post", return_value=(100, {"result": 100})
        ):
            resp = self.client.get(cb_url, {"state": state, "trackId": "12345", "success": "1", "status": "2"})
        self.assertEqual(resp.status_code, 502)
        tx.refresh_from_db()
        self.assertFalse(tx.is_terminal)

        with patch(
            "django_iran_payment.providers.zibal.ZibalProvider.verify",
            return_value=VerificationResult(succeeded=True, ref_id="777888", card_pan="6037991122334455", response_code="100"),
        ):
            resp = self.client.get(cb_url, {"state": state, "trackId": "12345", "success": "1", "status": "2"})

        self.assertEqual(resp.status_code, 302)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.SUCCEEDED)
        self.assertEqual(tx.ref_id, "777888")
        self.assertEqual(tx.payer_card_pan, "603799******4455")
        self.assertIn(("ok", tx.pk), events)
        self.client.get(cb_url, {"state": state, "trackId": "12345", "success": "1", "status": "2"})
        self.assertEqual(events.count(("ok", tx.pk)), 1)

        # Cancelled callback on a second transaction
        with patch(
            "django_iran_payment.providers.zibal.ZibalProvider.initiate",
            return_value=InitiationResult(
                flow="redirect",
                payment_url="https://gateway.zibal.ir/start/12346",
                provider_reference="12346",
            ),
        ):
            tx2, _ = PaymentService.start_payment(gateway=zibal, amount=order.amount, payable_object=order)
        state2 = parse_qs(urlsplit(tx2.callback_url).query)["state"][0]
        cb_url2 = reverse("django_iran_payment:callback", kwargs={"transaction_id": tx2.id})
        resp2 = self.client.get(cb_url2, {"state": state2, "trackId": "12346", "success": "0", "status": "3"})
        self.assertEqual(resp2.status_code, 302)
        tx2.refresh_from_db()
        self.assertEqual(tx2.status, PaymentTransaction.Status.CANCELLED)
        self.assertIn(("cancel", tx2.pk), events)
