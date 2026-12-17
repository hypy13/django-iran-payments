"""Tests for provider plugins, registry extensibility, and gateway API protocols."""

from unittest.mock import MagicMock, patch

from django.core.exceptions import ValidationError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from django_iran_payment.exceptions import InvalidCallbackError, ProviderAPIError
from django_iran_payment.models import PaymentGatewayConfig
from django_iran_payment.providers.base import BasePaymentProvider, CallbackPayload, InitiationResult, PaymentContext
from django_iran_payment.providers.card_to_card import CardToCardProvider
from django_iran_payment.providers.registry import ProviderRegistry, get_provider
from django_iran_payment.providers.validators import validate_iran_card_number, validate_iran_iban
from django_iran_payment.providers.zarinpal import ZarinpalProvider
from django_iran_payment.providers.zibal import ZibalProvider


class CustomTestPluginProvider(BasePaymentProvider):
    code = "custom_test"
    name = "Custom Test"
    default_title = "درگاه آزمایشی سفارشی"
    flow = "redirect"

    def initiate(self, *, transaction, config, context):
        return InitiationResult(flow="redirect", payment_url="https://example.com/pay", provider_reference="custom-1")


class RegistryAndValidatorTests(TestCase):
    def test_default_seeded_gateways_match_expected_active_states(self):
        gateways = {gw.slug: gw for gw in PaymentGatewayConfig.objects.all()}
        self.assertIn("card-to-card", gateways)
        self.assertIn("zibal", gateways)
        self.assertIn("zarinpal", gateways)

        self.assertTrue(gateways["card-to-card"].is_active)
        self.assertTrue(gateways["card-to-card"].is_default)
        self.assertFalse(gateways["zibal"].is_active)
        self.assertFalse(gateways["zarinpal"].is_active)

    @override_settings(
        IRAN_PAYMENT={"EXTRA_PROVIDERS": ["tests.test_providers_and_registry.CustomTestPluginProvider"]}
    )
    def test_extra_provider_plugin_registration(self):
        provider = get_provider("custom_test")
        self.assertIsNotNone(provider)
        self.assertEqual(provider.default_title, "درگاه آزمایشی سفارشی")

    def test_entrypoint_discovery_loads_external_plugin(self):
        fake_ep = MagicMock()
        fake_ep.name = "custom_ep"
        fake_ep.load.return_value = CustomTestPluginProvider

        reg = ProviderRegistry()
        with patch("django_iran_payment.providers.registry.entry_points", return_value=[fake_ep]):
            reg.autodiscover()
        self.assertIsNotNone(reg.get("custom_test"))

    def test_iran_card_and_iban_validators(self):
        # Any 16-digit card number (with Persian digits or separators) is normalized and accepted
        self.assertEqual(validate_iran_card_number("۶۰۳۷-۹۹۷۰-۰۰۰۰-۰۰۱۹"), "6037997000000019")
        self.assertEqual(validate_iran_card_number("6037997000000015"), "6037997000000015")
        with self.assertRaises(ValueError):
            validate_iran_card_number("603799700000001")
        with self.assertRaises(ValueError):
            validate_iran_card_number("603799700000001a")

        self.assertEqual(validate_iran_iban("IR06 2960 0000 0010 0324 2000 01"), "IR062960000000100324200001")
        with self.assertRaises(ValueError):
            validate_iran_iban("IR002960000000100324200001")


class GatewayAdapterTests(SimpleTestCase):
    def _dummy_tx(self, *, amount=100_000, currency="IRT", provider_reference="ref-1"):
        tx = MagicMock()
        tx.amount = amount
        tx.currency = currency
        tx.tracking_code = "IPAY-TEST01"
        tx.external_reference = "ORD-100"
        tx.provider_reference = provider_reference
        return tx

    def test_card_to_card_requires_valid_card_and_holder_when_complete(self):
        provider = CardToCardProvider()
        with self.assertRaises(ValidationError):
            provider.validate_config({"card_number": "", "account_holder": ""}, require_complete=True)

        result = provider.initiate(
            transaction=self._dummy_tx(),
            config={
                "card_number": "6037997000000019",
                "account_holder": "فروشگاه نمونه",
                "bank_name": "ملی",
            },
            context=PaymentContext(callback_url=""),
        )
        self.assertEqual(result.flow, "manual_receipt")
        self.assertEqual(result.instructions["formattedCardNumber"], "6037-9970-0000-0019")
        self.assertEqual(result.instructions["accountHolder"], "فروشگاه نمونه")

    def test_zibal_initiate_and_verify_toman_to_rial_conversion(self):
        calls = []

        def fake_post(url, payload, **kwargs):
            calls.append((url, payload))
            if url.endswith("/v1/request"):
                return 200, {"result": 100, "trackId": 987654321}
            return 200, {"result": 100, "amount": 1_000_000, "refNumber": 555666, "cardNumber": "603799******0014"}

        provider = ZibalProvider(http_post=fake_post)
        tx = self._dummy_tx(amount=100_000, currency="IRT", provider_reference="987654321")
        init = provider.initiate(
            transaction=tx,
            config={"merchant": "zibal", "sandbox": True},
            context=PaymentContext(callback_url="https://shop.test/cb"),
        )
        self.assertEqual(init.payment_url, "https://gateway.zibal.ir/start/987654321")
        self.assertEqual(calls[0][1]["amount"], 1_000_000)

        ver = provider.verify(
            transaction=tx,
            config={"merchant": "zibal", "sandbox": True},
            callback=CallbackPayload(provider_reference="987654321"),
        )
        self.assertTrue(ver.succeeded)
        self.assertEqual(ver.ref_id, "555666")

        # Amount mismatch must fail verification
        provider_mismatch = ZibalProvider(
            http_post=lambda url, payload, **kw: (200, {"result": 100, "amount": 999_000, "refNumber": 1})
        )
        bad_ver = provider_mismatch.verify(
            transaction=tx,
            config={"merchant": "zibal", "sandbox": True},
            callback=CallbackPayload(provider_reference="987654321"),
        )
        self.assertFalse(bad_ver.succeeded)

    def test_zibal_sandbox_uses_test_merchant_and_preserves_live_credentials(self):
        post = MagicMock(return_value=(200, {"result": 100, "trackId": 123}))
        provider = ZibalProvider(http_post=post)
        for merchant in ("", "live-merchant"):
            with self.subTest(merchant=merchant):
                config = {"sandbox": True, "merchant": merchant}
                self.assertEqual(provider.validate_config(config, require_complete=True)["merchant"], merchant)
                provider.initiate(
                    transaction=self._dummy_tx(currency="IRR"),
                    config=config,
                    context=PaymentContext(callback_url="https://shop.test/cb"),
                )
                self.assertEqual(post.call_args.args[1]["merchant"], "zibal")
                self.assertEqual(post.call_args.args[1]["amount"], 100_000)
        self.assertFalse(provider.is_configured({"merchant": "zibal"}))
        self.assertFalse(provider.is_configured({}))
        self.assertTrue(provider.is_configured({"merchant": "live-merchant"}))

    def test_zibal_rejects_invalid_initiation_responses(self):
        for response in (
            (503, {"result": 100, "trackId": 123}),
            (200, {"result": 100, "trackId": "../bad"}),
            (200, {"result": []}),
        ):
            with self.subTest(response=response), self.assertRaises(ProviderAPIError):
                ZibalProvider(http_post=MagicMock(return_value=response)).initiate(
                    transaction=self._dummy_tx(),
                    config={"sandbox": True},
                    context=PaymentContext(callback_url="https://shop.test/cb"),
                )

    def test_zibal_verify_uses_only_the_stored_tracking_id(self):
        post = MagicMock()
        provider = ZibalProvider(http_post=post)
        for reference in ("", "ABC", "456"):
            with self.subTest(reference=reference), self.assertRaises(InvalidCallbackError):
                provider.verify(
                    transaction=self._dummy_tx(provider_reference="123"),
                    config={"sandbox": True},
                    callback=CallbackPayload(provider_reference=reference),
                )
        post.assert_not_called()

    def test_zibal_distinguishes_cancellation_from_other_unsuccessful_callbacks(self):
        factory = RequestFactory()
        provider = ZibalProvider()
        for status, cancelled in (("3", True), ("5", False), ("", False)):
            with self.subTest(status=status):
                request = factory.get("/callback/", {"trackId": "123", "success": "0", "status": status})
                self.assertEqual(provider.parse_callback(request).is_cancelled, cancelled)

    def test_zibal_verify_reconciles_already_verified_payments(self):
        post = MagicMock(side_effect=[
            (200, {"result": 201}),
            (200, {"result": 100, "status": 1, "amount": 100_000, "orderId": "ORD-100", "refNumber": 456}),
        ])
        result = ZibalProvider(http_post=post).verify(
            transaction=self._dummy_tx(currency="IRR", provider_reference="123"),
            config={"sandbox": True},
            callback=CallbackPayload(provider_reference="123"),
        )
        self.assertTrue(result.succeeded)
        self.assertTrue(result.already_verified)
        self.assertEqual(result.response_code, "201")
        self.assertEqual(result.ref_id, "456")
        self.assertEqual(
            [call.args[0] for call in post.call_args_list],
            ["https://gateway.zibal.ir/v1/verify", "https://gateway.zibal.ir/v1/inquiry"],
        )
        for call in post.call_args_list:
            self.assertEqual(call.args[1], {"merchant": "zibal", "trackId": 123})

    def test_zibal_verify_rejects_inconclusive_responses(self):
        for responses in (
            [(200, {"result": 100})],
            [(200, {"result": 100, "amount": 100_000.5})],
            [(200, {"result": 201}), (200, {"result": 100, "status": 2, "amount": 100_000})],
            [ProviderAPIError("timeout")],
        ):
            with self.subTest(responses=responses), self.assertRaises(ProviderAPIError):
                ZibalProvider(http_post=MagicMock(side_effect=responses)).verify(
                    transaction=self._dummy_tx(currency="IRR", provider_reference="123"),
                    config={"sandbox": True},
                    callback=CallbackPayload(provider_reference="123"),
                )

    def test_zibal_verify_returns_definitive_failures(self):
        for data, code in (
            ({"result": 202}, "202"),
            ({"result": 203}, "203"),
            ({"result": 100, "amount": 100_000, "orderId": "OTHER"}, "order_mismatch"),
        ):
            with self.subTest(data=data):
                result = ZibalProvider(http_post=MagicMock(return_value=(200, data))).verify(
                    transaction=self._dummy_tx(currency="IRR", provider_reference="123"),
                    config={"sandbox": True},
                    callback=CallbackPayload(provider_reference="123"),
                )
                self.assertFalse(result.succeeded)
                self.assertEqual(result.response_code, code)

    def test_zarinpal_sandbox_initiate_and_verify(self):
        calls = []

        def fake_post(url, payload, **kwargs):
            calls.append((url, payload))
            if "request.json" in url:
                return 200, {"data": {"code": 100, "authority": "A00000000000000000000000000000012345"}}
            return 200, {"data": {"code": 100, "ref_id": 889900, "card_pan": "621986******1234"}}

        provider = ZarinpalProvider(http_post=fake_post)
        tx = self._dummy_tx(amount=250_000, currency="IRT")
        merchant_uuid = "11111111-2222-3333-4444-555555555555"

        init = provider.initiate(
            transaction=tx,
            config={"merchant_id": merchant_uuid, "sandbox": True},
            context=PaymentContext(callback_url="https://shop.test/cb"),
        )
        self.assertIn("https://sandbox.zarinpal.com/pg/StartPay/", init.payment_url)
        self.assertEqual(calls[0][1]["currency"], "IRT")

        ver = provider.verify(
            transaction=tx,
            config={"merchant_id": merchant_uuid, "sandbox": True},
            callback=CallbackPayload(provider_reference=init.provider_reference),
        )
        self.assertTrue(ver.succeeded)
        self.assertEqual(ver.ref_id, "889900")
        self.assertEqual(ver.card_pan, "621986******1234")

        bad_provider = ZarinpalProvider(http_post=lambda u, p, **kw: (200, {"errors": {"message": "bad merchant"}}))
        with self.assertRaises(ProviderAPIError):
            bad_provider.initiate(
                transaction=tx,
                config={"merchant_id": merchant_uuid, "sandbox": False},
                context=PaymentContext(callback_url="https://shop.test/cb"),
            )
