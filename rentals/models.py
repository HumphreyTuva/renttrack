import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone


class Property(models.Model):
    """A building / compound managed under the platform."""
    name = models.CharField(max_length=150)
    location = models.CharField(max_length=200, blank=True)
    owner_name = models.CharField(max_length=150, blank=True)
    paybill_or_till = models.CharField(
        max_length=20,
        help_text="Safaricom Paybill or Till number this property collects rent on.",
    )
    is_till = models.BooleanField(
        default=False, help_text="Check if the number above is a Buy Goods till, not a paybill."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Properties"

    def __str__(self):
        return self.name


class Caretaker(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="caretaker_profile")
    phone = models.CharField(max_length=15)
    properties = models.ManyToManyField(Property, related_name="caretakers", blank=True)

    def __str__(self):
        return self.user.get_full_name() or self.user.username


class Unit(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="units")
    label = models.CharField(max_length=50, help_text="e.g. A1, House 4, Room 12")
    monthly_rent = models.DecimalField(max_digits=10, decimal_places=2)
    is_occupied = models.BooleanField(default=False)

    class Meta:
        unique_together = ("property", "label")
        ordering = ["property", "label"]

    def __str__(self):
        return f"{self.property.name} - {self.label}"


class Tenant(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tenant_profile", null=True, blank=True
    )
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=15, help_text="Format 2547XXXXXXXX, used to match STK push & C2B payments")
    unit = models.OneToOneField(Unit, on_delete=models.SET_NULL, null=True, blank=True, related_name="tenant")
    account_reference = models.CharField(
        max_length=30,
        unique=True,
        help_text="Unique code tenant uses as M-Pesa account number, e.g. unit label or auto id",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.account_reference})"

    def save(self, *args, **kwargs):
        if not self.account_reference and self.unit:
            self.account_reference = self.unit.label.upper().replace(" ", "")
        super().save(*args, **kwargs)


class RentPeriod(models.Model):
    """One billing cycle (typically a calendar month) for a tenant."""
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rent_periods")
    month = models.DateField(help_text="Use the 1st of the billing month, e.g. 2026-08-01")
    amount_due = models.DecimalField(max_digits=10, decimal_places=2)
    due_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("tenant", "month")
        ordering = ["-month"]

    def __str__(self):
        return f"{self.tenant.name} - {self.month:%B %Y}"

    @property
    def amount_paid(self):
        total = self.payments.filter(status=Payment.STATUS_SUCCESS).aggregate(s=Sum("amount"))["s"]
        return total or Decimal("0.00")

    @property
    def balance(self):
        return self.amount_due - self.amount_paid

    @property
    def status(self):
        paid = self.amount_paid
        if paid <= 0:
            return "unpaid"
        if paid < self.amount_due:
            return "partial"
        return "full"

    @property
    def status_color(self):
        return {"unpaid": "red", "partial": "amber", "full": "green"}[self.status]


class Payment(models.Model):
    """
    A single M-Pesa transaction. Records are only ever created from a verified
    Daraja callback (STK push result) or a Daraja C2B confirmation push —
    never typed in manually — so mpesa_receipt is always the authoritative,
    unforgeable Safaricom receipt number.
    """
    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
    ]

    SOURCE_STK = "stk"
    SOURCE_C2B = "c2b"
    SOURCE_CHOICES = [
        (SOURCE_STK, "STK Push (in-app)"),
        (SOURCE_C2B, "C2B (paid directly to paybill/till)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments")
    rent_period = models.ForeignKey(
        RentPeriod, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments"
    )
    property = models.ForeignKey(Property, on_delete=models.SET_NULL, null=True, blank=True)

    amount = models.DecimalField(max_digits=10, decimal_places=2)
    phone_used = models.CharField(
        max_length=15, blank=True,
        help_text="Actual phone that paid — may differ from the tenant's own phone (e.g. a parent paying on their behalf).",
    )
    payer_note = models.CharField(
        max_length=100, blank=True,
        help_text="Optional free-text note on who paid, e.g. 'Paid by mother'.",
    )
    account_reference = models.CharField(max_length=30, blank=True)

    mpesa_receipt = models.CharField(max_length=20, unique=True, null=True, blank=True)
    checkout_request_id = models.CharField(max_length=60, blank=True, help_text="STK push CheckoutRequestID")
    merchant_request_id = models.CharField(max_length=60, blank=True)

    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_STK)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    result_desc = models.CharField(max_length=255, blank=True)

    transaction_time = models.DateTimeField(null=True, blank=True)
    raw_callback = models.JSONField(null=True, blank=True, help_text="Full Daraja payload, kept for audit trail")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.mpesa_receipt or self.checkout_request_id} - KES {self.amount}"

    def mark_success(self, receipt, amount, phone, transaction_time=None, raw=None):
        self.mpesa_receipt = receipt
        self.amount = amount
        self.phone_used = phone
        self.status = self.STATUS_SUCCESS
        self.transaction_time = transaction_time or timezone.now()
        if raw is not None:
            self.raw_callback = raw
        self.save()
