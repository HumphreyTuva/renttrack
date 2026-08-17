import json
import logging
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout, authenticate
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils.crypto import constant_time_compare
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import daraja
from .models import Caretaker, Tenant, RentPeriod, Payment

logger = logging.getLogger("rentals.mpesa")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def _post_login_redirect(user):
    if hasattr(user, "tenant_profile"):
        return redirect("tenant_dashboard")
    return redirect("dashboard")


def login_view(request):
    if request.user.is_authenticated:
        return _post_login_redirect(request.user)
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        user = authenticate(request, username=username, password=password)
        if user is not None:
            auth_login(request, user)
            return _post_login_redirect(user)
        messages.error(request, "Incorrect username or password.")
    return render(request, "rentals/login.html")


def logout_view(request):
    auth_logout(request)
    return redirect("login")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _current_month():
    today = timezone.localdate()
    return date(today.year, today.month, 1)


def _get_or_create_period(tenant, month=None):
    month = month or _current_month()
    period, _ = RentPeriod.objects.get_or_create(
        tenant=tenant,
        month=month,
        defaults={
            "amount_due": tenant.unit.monthly_rent if tenant.unit else 0,
            "due_date": month,
        },
    )
    return period


def _callback_authorized(request):
    token = settings.MPESA_CALLBACK_TOKEN
    if not token:
        return True
    return constant_time_compare(request.GET.get("token", ""), token)


def _unauthorized_callback_response():
    logger.warning("Rejected Daraja callback with an invalid token.")
    return JsonResponse({"ResultCode": 1, "ResultDesc": "Unauthorized"}, status=403)


# ---------------------------------------------------------------------------
# Caretaker dashboard
# ---------------------------------------------------------------------------

@login_required
def dashboard(request):
    if not hasattr(request.user, "caretaker_profile"):
        return redirect("tenant_dashboard")
    caretaker = get_object_or_404(Caretaker, user=request.user)
    month = _current_month()

    tenants = (
        Tenant.objects.filter(unit__property__in=caretaker.properties.all(), is_active=True)
        .select_related("unit", "unit__property")
        .order_by("unit__property__name", "unit__label")
    )

    rows = []
    total_expected = 0
    total_collected = 0
    for tenant in tenants:
        period = _get_or_create_period(tenant, month)
        rows.append({"tenant": tenant, "period": period})
        total_expected += period.amount_due
        total_collected += period.amount_paid

    context = {
        "caretaker": caretaker,
        "month": month,
        "rows": rows,
        "total_expected": total_expected,
        "total_collected": total_collected,
        "total_balance": total_expected - total_collected,
    }
    return render(request, "rentals/dashboard.html", context)


@login_required
def tenant_detail(request, tenant_id):
    caretaker = get_object_or_404(Caretaker, user=request.user)
    tenant = get_object_or_404(
        Tenant, id=tenant_id, unit__property__in=caretaker.properties.all()
    )
    period = _get_or_create_period(tenant)
    history = tenant.rent_periods.all().prefetch_related("payments")
    context = {"tenant": tenant, "period": period, "history": history}
    return render(request, "rentals/tenant_detail.html", context)


# ---------------------------------------------------------------------------
# Payment initiation (STK push) — shared by caretaker-triggered and
# tenant self-service flows. Either way, the Payment only ever gets marked
# successful by the Daraja callback below, never by this function directly.
# ---------------------------------------------------------------------------

def _send_stk_and_record(tenant, period, amount, payer_phone=None, payer_note=""):
    """
    payer_phone lets anyone — the tenant or someone paying on their behalf,
    e.g. a parent — receive the STK prompt on their own phone. The payment
    still always resolves back to this tenant/rent_period via the
    account_reference, regardless of whose phone actually paid.
    """
    phone = payer_phone or tenant.phone
    result = daraja.stk_push(
        phone=phone,
        amount=amount,
        account_reference=tenant.account_reference,
        transaction_desc=f"Rent {period.month:%b %Y}",
    )
    return Payment.objects.create(
        tenant=tenant,
        rent_period=period,
        property=tenant.unit.property if tenant.unit else None,
        amount=amount,
        phone_used=daraja.normalize_phone(phone),
        payer_note=payer_note,
        account_reference=tenant.account_reference,
        checkout_request_id=result.get("CheckoutRequestID", ""),
        merchant_request_id=result.get("MerchantRequestID", ""),
        source=Payment.SOURCE_STK,
        status=Payment.STATUS_PENDING,
        raw_callback=result,
    )


@login_required
@require_POST
def initiate_payment(request, tenant_id):
    """Caretaker triggers an STK push on behalf of a tenant."""
    caretaker = get_object_or_404(Caretaker, user=request.user)
    tenant = get_object_or_404(
        Tenant, id=tenant_id, unit__property__in=caretaker.properties.all()
    )
    period = _get_or_create_period(tenant)

    try:
        amount = int(request.POST.get("amount", 0))
    except ValueError:
        amount = 0

    payer_phone = request.POST.get("payer_phone", "").strip() or None
    payer_note = request.POST.get("payer_note", "").strip()

    if amount <= 0:
        messages.error(request, "Enter a valid amount before sending the STK push.")
        return redirect("tenant_detail", tenant_id=tenant.id)

    try:
        _send_stk_and_record(tenant, period, amount, payer_phone=payer_phone, payer_note=payer_note)
    except daraja.DarajaError as exc:
        logger.exception("STK push failed for tenant %s", tenant.id)
        messages.error(request, f"Could not send STK push: {exc}")
        return redirect("tenant_detail", tenant_id=tenant.id)

    messages.success(
        request, f"STK push sent to {payer_phone or tenant.phone}. Ask them to enter their M-Pesa PIN."
    )
    return redirect("tenant_detail", tenant_id=tenant.id)


@login_required
def payment_status(request, tenant_id):
    """Lightweight polling endpoint the tenant detail page can call to refresh status."""
    caretaker = get_object_or_404(Caretaker, user=request.user)
    tenant = get_object_or_404(
        Tenant, id=tenant_id, unit__property__in=caretaker.properties.all()
    )
    period = _get_or_create_period(tenant)
    return JsonResponse(
        {
            "status": period.status,
            "amount_paid": str(period.amount_paid),
            "amount_due": str(period.amount_due),
            "balance": str(period.balance),
        }
    )


# ---------------------------------------------------------------------------
# Tenant self-service dashboard
# ---------------------------------------------------------------------------

@login_required
def tenant_dashboard(request):
    tenant = get_object_or_404(Tenant, user=request.user)
    period = _get_or_create_period(tenant)
    history = tenant.rent_periods.all().prefetch_related("payments")
    context = {"tenant": tenant, "period": period, "history": history}
    return render(request, "rentals/tenant_dashboard.html", context)


@login_required
@require_POST
def tenant_pay(request):
    """Tenant pays their own rent — same STK push path, just triggered by
    the tenant instead of the caretaker."""
    tenant = get_object_or_404(Tenant, user=request.user)
    period = _get_or_create_period(tenant)

    try:
        amount = int(request.POST.get("amount", 0))
    except ValueError:
        amount = 0

    payer_phone = request.POST.get("payer_phone", "").strip() or None
    payer_note = request.POST.get("payer_note", "").strip()

    if amount <= 0:
        messages.error(request, "Enter a valid amount to pay.")
        return redirect("tenant_dashboard")

    try:
        _send_stk_and_record(tenant, period, amount, payer_phone=payer_phone, payer_note=payer_note)
    except daraja.DarajaError as exc:
        logger.exception("STK push failed for tenant %s (self-service)", tenant.id)
        messages.error(request, f"Could not send STK push: {exc}")
        return redirect("tenant_dashboard")

    messages.success(
        request,
        f"Check {'that' if payer_phone else 'your'} phone ({payer_phone or tenant.phone}) "
        "and enter the M-Pesa PIN to complete payment.",
    )
    return redirect("tenant_dashboard")


@login_required
def tenant_payment_status(request):
    """Polling endpoint the tenant dashboard uses to auto-refresh after paying."""
    tenant = get_object_or_404(Tenant, user=request.user)
    period = _get_or_create_period(tenant)
    latest_payment = tenant.payments.order_by("-created_at").first()
    return JsonResponse(
        {
            "status": period.status,
            "amount_paid": str(period.amount_paid),
            "amount_due": str(period.amount_due),
            "balance": str(period.balance),
            "latest_payment_status": latest_payment.status if latest_payment else None,
        }
    )


# ---------------------------------------------------------------------------
# Daraja callbacks — these are the ONLY place Payment rows get marked
# successful. Nothing typed by a human ever changes payment status.
# ---------------------------------------------------------------------------

@csrf_exempt
@require_POST
def stk_callback(request):
    if not _callback_authorized(request):
        return _unauthorized_callback_response()

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        logger.error("Bad STK callback payload: %s", request.body)
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid payload"})

    logger.info("STK callback received: %s", payload)

    stk = payload.get("Body", {}).get("stkCallback", {})
    checkout_id = stk.get("CheckoutRequestID")
    result_code = stk.get("ResultCode")
    result_desc = stk.get("ResultDesc", "")

    try:
        payment = Payment.objects.get(checkout_request_id=checkout_id)
    except Payment.DoesNotExist:
        logger.error("No matching Payment for CheckoutRequestID %s", checkout_id)
        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

    payment.raw_callback = payload
    payment.result_desc = result_desc

    if result_code == 0:
        items = {
            i["Name"]: i.get("Value")
            for i in stk.get("CallbackMetadata", {}).get("Item", [])
        }
        receipt = items.get("MpesaReceiptNumber")
        if payment.status == Payment.STATUS_SUCCESS:
            logger.info("Duplicate successful STK callback ignored for %s", checkout_id)
            return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
        if receipt and Payment.objects.filter(mpesa_receipt=receipt).exclude(pk=payment.pk).exists():
            logger.warning("Duplicate M-Pesa receipt %s ignored for CheckoutRequestID %s", receipt, checkout_id)
            return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
        try:
            payment.mark_success(
                receipt=receipt,
                amount=items.get("Amount", payment.amount),
                phone=str(items.get("PhoneNumber", payment.phone_used)),
            )
        except IntegrityError:
            logger.exception("Could not mark STK payment successful for %s", checkout_id)
            return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
    else:
        payment.status = Payment.STATUS_FAILED
        payment.save()

    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def c2b_validation(request):
    if not _callback_authorized(request):
        return _unauthorized_callback_response()

    """
    Called by Safaricom before completing a direct paybill/till payment.
    We accept anything; Safaricom penalizes hosts that reject too much,
    and unmatched account references still get flagged for manual review
    in c2b_confirmation rather than silently dropped.
    """
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        payload = {}
    logger.info("C2B validation: %s", payload)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def c2b_confirmation(request):
    if not _callback_authorized(request):
        return _unauthorized_callback_response()

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        logger.error("Bad C2B confirmation payload: %s", request.body)
        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

    logger.info("C2B confirmation received: %s", payload)

    account_ref = (payload.get("BillRefNumber") or "").strip().upper()
    receipt = payload.get("TransID")
    amount = payload.get("TransAmount")
    phone = str(payload.get("MSISDN", ""))

    tenant = Tenant.objects.filter(account_reference__iexact=account_ref).first()
    period = _get_or_create_period(tenant) if tenant else None

    Payment.objects.create(
        tenant=tenant,
        rent_period=period,
        property=tenant.unit.property if (tenant and tenant.unit) else None,
        amount=amount or 0,
        phone_used=phone,
        account_reference=account_ref,
        mpesa_receipt=receipt,
        source=Payment.SOURCE_C2B,
        status=Payment.STATUS_SUCCESS,
        transaction_time=timezone.now(),
        raw_callback=payload,
        result_desc="Matched to tenant" if tenant else "Unmatched account reference — needs manual review",
    )
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
