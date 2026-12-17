"""Optional model mixin enabling any outer Django model to query its payment transactions."""

from __future__ import annotations

from django.contrib.contenttypes.fields import GenericRelation
from django.db import models


class PayableModelMixin(models.Model):
    """Attach a reverse GenericRelation to PaymentTransaction on any outer model."""

    payment_transactions = GenericRelation(
        "django_iran_payment.PaymentTransaction",
        content_type_field="content_type",
        object_id_field="object_id",
        related_query_name="%(app_label)s_%(class)s",
    )

    class Meta:
        abstract = True

    @property
    def latest_payment_transaction(self):
        return self.payment_transactions.order_by("-created_at").first()

    @property
    def has_succeeded_payment(self) -> bool:
        from .models import PaymentTransaction

        return self.payment_transactions.filter(status=PaymentTransaction.Status.SUCCEEDED).exists()
