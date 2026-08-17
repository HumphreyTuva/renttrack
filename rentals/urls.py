from django.urls import path

from . import views

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("tenant/<int:tenant_id>/", views.tenant_detail, name="tenant_detail"),
    path("tenant/<int:tenant_id>/pay/", views.initiate_payment, name="initiate_payment"),
    path("tenant/<int:tenant_id>/status/", views.payment_status, name="payment_status"),

    # Tenant self-service
    path("my/dashboard/", views.tenant_dashboard, name="tenant_dashboard"),
    path("my/pay/", views.tenant_pay, name="tenant_pay"),
    path("my/status/", views.tenant_payment_status, name="tenant_payment_status"),

    # Daraja callbacks (no login — Safaricom calls these directly)
    path("mpesa/stk-callback/", views.stk_callback, name="stk_callback"),
    path("mpesa/c2b/validation/", views.c2b_validation, name="c2b_validation"),
    path("mpesa/c2b/confirmation/", views.c2b_confirmation, name="c2b_confirmation"),
]
