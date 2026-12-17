"""Seed default gateway configurations: Card-to-Card active, Zibal and Zarinpal inactive."""

from django.db import migrations


DEFAULT_GATEWAYS = (
    {
        "slug": "card-to-card",
        "provider": "card_to_card",
        "title": "کارت به کارت",
        "payment_type": "card_to_card",
        "is_active": True,
        "is_default": True,
        "sort_order": 1,
        "currency": "IRT",
        "public_settings": {
            "instructions": "لطفاً مبلغ دقیق سفارش را به کارت زیر واریز کرده و شماره پیگیری و ۴ رقم آخر کارت خود را ثبت کنید.",
            "require_receipt_image": False,
            "expiry_minutes": 1440,
        },
    },
    {
        "slug": "zibal",
        "provider": "zibal",
        "title": "درگاه پرداخت زیبال",
        "payment_type": "direct",
        "is_active": False,
        "is_default": False,
        "sort_order": 2,
        "currency": "IRT",
        "public_settings": {"sandbox": False, "timeout_seconds": 15},
    },
    {
        "slug": "zarinpal",
        "provider": "zarinpal",
        "title": "درگاه پرداخت زرین‌پال",
        "payment_type": "direct",
        "is_active": False,
        "is_default": False,
        "sort_order": 3,
        "currency": "IRT",
        "public_settings": {"sandbox": False, "timeout_seconds": 15},
    },
)


def seed_default_gateways(apps, schema_editor):
    PaymentGatewayConfig = apps.get_model("django_iran_payment", "PaymentGatewayConfig")
    db_alias = schema_editor.connection.alias
    for item in DEFAULT_GATEWAYS:
        PaymentGatewayConfig.objects.using(db_alias).get_or_create(
            slug=item["slug"],
            defaults=item,
        )


def unseed_default_gateways(apps, schema_editor):
    PaymentGatewayConfig = apps.get_model("django_iran_payment", "PaymentGatewayConfig")
    db_alias = schema_editor.connection.alias
    PaymentGatewayConfig.objects.using(db_alias).filter(
        slug__in=[item["slug"] for item in DEFAULT_GATEWAYS]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("django_iran_payment", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_default_gateways, unseed_default_gateways),
    ]
