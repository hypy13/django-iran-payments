"""Tests for database encryption, key rotation, and payload sanitization."""

from cryptography.fernet import Fernet
from django.db import connection
from django.test import TestCase, override_settings

from django_iran_payment.crypto import (
    CIPHER_PREFIX,
    decrypt_json,
    encrypt_json,
    mask_card_number,
    mask_secret,
    sanitize_payload,
)
from django_iran_payment.models import PaymentGatewayConfig


class CryptoAndFieldTests(TestCase):
    def test_encrypted_json_field_stores_ciphertext_in_database(self):
        secret_merchant = "11111111-2222-3333-4444-555555555555"
        gateway = PaymentGatewayConfig.objects.get(slug="zarinpal")
        gateway.set_config({"merchant_id": secret_merchant, "sandbox": True})
        gateway.save()

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT encrypted_credentials FROM django_iran_payment_paymentgatewayconfig WHERE id = %s",
                [gateway.pk],
            )
            (raw_db_value,) = cursor.fetchone()

        self.assertTrue(raw_db_value.startswith(CIPHER_PREFIX))
        self.assertNotIn(secret_merchant, raw_db_value)

        reloaded = PaymentGatewayConfig.objects.get(pk=gateway.pk)
        self.assertEqual(reloaded.get_config()["merchant_id"], secret_merchant)

    def test_multifernet_key_rotation(self):
        old_key = Fernet.generate_key().decode("ascii")
        new_key = Fernet.generate_key().decode("ascii")

        with override_settings(IRAN_PAYMENT={"ENCRYPTION_KEY": old_key}):
            token = encrypt_json({"merchant": "zibal-secret"})

        with override_settings(IRAN_PAYMENT={"ENCRYPTION_KEY": [new_key, old_key]}):
            self.assertEqual(decrypt_json(token), {"merchant": "zibal-secret"})
            rotated_token = encrypt_json({"merchant": "zibal-secret"})

        with override_settings(IRAN_PAYMENT={"ENCRYPTION_KEY": new_key}):
            self.assertEqual(decrypt_json(rotated_token), {"merchant": "zibal-secret"})

    def test_masking_and_sanitization(self):
        self.assertEqual(mask_secret("1234567890"), "••••••7890")
        self.assertEqual(mask_card_number("6037-9911-2233-4455"), "603799******4455")
        cleaned = sanitize_payload(
            {
                "merchant_id": "abc-12345678",
                "token": "secret-token-xyz",
                "nested": {"card_number": "6037991122334455", "amount": 50000},
            }
        )
        self.assertNotIn("abc-12345678", str(cleaned))
        self.assertNotIn("secret-token-xyz", str(cleaned))
        self.assertEqual(cleaned["nested"]["card_number"], "603799******4455")
        self.assertEqual(cleaned["nested"]["amount"], 50000)
