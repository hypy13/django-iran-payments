"""Tests for schema-driven Django Admin forms and transaction approval actions."""

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase

from django_iran_payment.admin import CardToCardReceiptAdmin, PaymentGatewayConfigAdmin
from django_iran_payment.forms import PaymentGatewayConfigAdminForm
from django_iran_payment.models import CardToCardReceipt, PaymentGatewayConfig, PaymentTransaction
from django_iran_payment.services import PaymentService
from tests.models import SampleOrder


class AdminTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.staff = get_user_model().objects.create_superuser(username="admin", email="a@b.com", password="pw")

    def test_gateway_admin_form_masks_and_preserves_existing_secrets(self):
        gw = PaymentGatewayConfig.objects.get(slug="zarinpal")
        gw.set_config({"merchant_id": "11111111-2222-3333-4444-555555555555", "sandbox": True})
        gw.save()

        # Render form: secret value must not appear in HTML
        form_render = PaymentGatewayConfigAdminForm(instance=gw)
        rendered_html = form_render.as_p()
        self.assertNotIn("11111111-2222-3333-4444-555555555555", rendered_html)
        self.assertIn("5555", rendered_html)

        # Submit edit leaving secret field blank -> preserves existing merchant_id
        form_submit = PaymentGatewayConfigAdminForm(
            data={
                "provider": gw.provider,
                "slug": gw.slug,
                "title": "زرین‌پال ویرایش‌شده",
                "payment_type": gw.payment_type,
                "is_active": "on",
                "sort_order": 3,
                "tax_rate_basis_points": 0,
                "min_amount": 0,
                "currency": "IRT",
                "cfg_merchant_id": "",
                "cfg_sandbox": "on",
                "cfg_timeout_seconds": 20,
            },
            instance=gw,
        )
        self.assertTrue(form_submit.is_valid(), form_submit.errors)
        saved = form_submit.save()
        self.assertEqual(saved.get_config()["merchant_id"], "11111111-2222-3333-4444-555555555555")
        self.assertTrue(saved.is_active)

    def test_admin_cannot_activate_unconfigured_gateway(self):
        gw = PaymentGatewayConfig.objects.get(slug="zarinpal")
        form = PaymentGatewayConfigAdminForm(
            data={
                "provider": gw.provider,
                "slug": gw.slug,
                "title": gw.title,
                "payment_type": gw.payment_type,
                "is_active": "on",
                "sort_order": 3,
                "tax_rate_basis_points": 0,
                "min_amount": 0,
                "currency": "IRT",
                "cfg_merchant_id": "",
            },
            instance=gw,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("cfg_merchant_id", form.errors)

    def test_receipt_admin_approve_action_marks_transaction_succeeded(self):
        c2c = PaymentGatewayConfig.objects.get(slug="card-to-card")
        c2c.set_config({"card_number": "6037997000000019", "account_holder": "مالک"})
        c2c.save()
        order = SampleOrder.objects.create(order_number="ORD-ADM-1", amount=100_000)
        tx, _ = PaymentService.start_payment(gateway=c2c, amount=100_000, payable_object=order)
        receipt = PaymentService.submit_card_to_card_receipt(tx, reference_number="445566")

        req = self.factory.post("/admin/")
        req.user = self.staff
        setattr(req, "session", "session")
        setattr(req, "_messages", FallbackStorage(req))

        receipt_admin = CardToCardReceiptAdmin(CardToCardReceipt, AdminSite())
        receipt_admin.actions[0](receipt_admin, req, CardToCardReceipt.objects.filter(pk=receipt.pk))

        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.SUCCEEDED)

        gw_admin = PaymentGatewayConfigAdmin(PaymentGatewayConfig, AdminSite())
        self.assertTrue(len(gw_admin.get_fieldsets(req, c2c)) >= 3)
