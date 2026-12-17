"""Sample outer-project models used only during standalone plugin tests."""

import uuid

from django.db import models

from django_iran_payment.mixins import PayableModelMixin


class SampleOrder(PayableModelMixin, models.Model):
    order_number = models.CharField(max_length=40, unique=True)
    amount = models.PositiveBigIntegerField()
    is_paid = models.BooleanField(default=False)

    class Meta:
        app_label = "tests"

    def __str__(self) -> str:
        return self.order_number


class SampleUUIDInvoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice_code = models.CharField(max_length=40, unique=True)
    total = models.PositiveBigIntegerField()

    class Meta:
        app_label = "tests"

    def __str__(self) -> str:
        return self.invoice_code
