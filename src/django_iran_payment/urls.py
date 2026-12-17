"""URL configuration for django-iran-payment."""

from django.urls import path

from . import views

app_name = "django_iran_payment"

urlpatterns = [
    path("gateways/", views.gateway_list_view, name="gateway-list"),
    path("callback/<uuid:transaction_id>/", views.payment_callback_view, name="callback"),
    path("transactions/<uuid:transaction_id>/", views.transaction_detail_view, name="transaction-detail"),
    path("transactions/<uuid:transaction_id>/card-receipt/", views.submit_card_receipt_view, name="submit-card-receipt"),
]
