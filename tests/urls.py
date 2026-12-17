from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("iran-payment/", include("django_iran_payment.urls")),
]
