# django-iran-payment

A loosely coupled, extensible Django payment plugin for Iranian payment methods and gateways.

## Features

- **Plugin & Strategy Architecture**: Clean `BasePaymentProvider` interface + `ProviderRegistry` supporting built-in providers, `IRAN_PAYMENT["EXTRA_PROVIDERS"]`, and Python `entry_points` (`django_iran_payment.providers`).
- **Built-in Providers**:
  - `card_to_card` (کارت به کارت) — **active by default** with card/IBAN validation, instructions delivery, buyer receipt submission, and Django Admin Approve/Reject workflow.
  - `zibal` (زیبال) — **inactive by default**, v1 `request`/`verify` with sandbox support.
  - `zarinpal` (زرین‌پال) — **inactive by default**, v4 `request`/`verify` with sandbox support.
- **Admin-Configured, Database-Encrypted Secrets**: Configure merchant IDs, bank card numbers, and IBANs directly in Django Admin (no `.env` gateway credentials needed). Secrets are encrypted at rest via `MultiFernet` (AES-128-CBC + HMAC-SHA256) and masked in Admin forms.
- **Transaction History & Audit Log**: Every attempt is stored in `PaymentTransaction` with an append-only `PaymentTransactionEvent` timeline and `CardToCardReceipt` review records.
- **Outer-Project Referenceability**: Transactions link to any model (`Order`, `Invoice`, `Subscription`, etc.) via `GenericForeignKey` (`payable_object`) + `external_reference`, optional `PayableModelMixin`, and Django signals (`payment_succeeded`, `payment_failed`, `payment_cancelled`, `payment_receipt_submitted`).

## Quick Start

1. Add `django_iran_payment` (after `django.contrib.contenttypes`) to `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    ...,
    "django.contrib.contenttypes",
    "django_iran_payment",
]
```

2. Include URLs:

```python
from django.urls import include, path

urlpatterns = [
    path("iran-payment/", include("django_iran_payment.urls")),
]
```

3. Run migrations:

```bash
python manage.py migrate
```

4. Reference transactions from any outer model (optional mixin or direct service call):

```python
from django.db import models
from django_iran_payment.mixins import PayableModelMixin

class Order(PayableModelMixin, models.Model):
    order_number = models.CharField(max_length=32, unique=True)
    total = models.PositiveBigIntegerField()
```

5. Start a payment and listen to signals:

```python
from django.dispatch import receiver
from django_iran_payment.models import PaymentGatewayConfig
from django_iran_payment.services import PaymentService
from django_iran_payment.signals import payment_succeeded, payment_failed

gateway = PaymentGatewayConfig.objects.get(slug="card-to-card")
tx, result = PaymentService.start_payment(
    gateway=gateway,
    amount=order.total,
    payable_object=order,
    external_reference=order.order_number,
    description=f"Order {order.order_number}",
)

@receiver(payment_succeeded)
def on_payment_succeeded(sender, transaction, **kwargs):
    order = transaction.payable_object
    if order is not None:
        ...
```

## Extending with Custom Providers

Implement `BasePaymentProvider` and register via `IRAN_PAYMENT["EXTRA_PROVIDERS"]` or an entry point under `django_iran_payment.providers`:

```python
from django_iran_payment.providers.base import BasePaymentProvider, ProviderField

class MyGatewayProvider(BasePaymentProvider):
    code = "my_gateway"
    name = "My Gateway"
    default_title = "درگاه اختصاصی"
    flow = "redirect"
    supported_types = frozenset({"direct"})
    config_schema = (
        ProviderField(name="api_key", label="کلید API", field_type="password", secret=True, required=True),
    )
```
