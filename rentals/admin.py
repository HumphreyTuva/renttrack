from django.contrib import admin

from .models import Property, Caretaker, Unit, Tenant, RentPeriod, Payment


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "paybill_or_till", "is_till")
    search_fields = ("name", "location")


@admin.register(Caretaker)
class CaretakerAdmin(admin.ModelAdmin):
    list_display = ("user", "phone")
    filter_horizontal = ("properties",)


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("property", "label", "monthly_rent", "is_occupied")
    list_filter = ("property", "is_occupied")


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "unit", "account_reference", "is_active")
    search_fields = ("name", "phone", "account_reference")
    list_filter = ("is_active",)


@admin.register(RentPeriod)
class RentPeriodAdmin(admin.ModelAdmin):
    list_display = ("tenant", "month", "amount_due", "amount_paid", "status")
    list_filter = ("month",)

    def amount_paid(self, obj):
        return obj.amount_paid

    def status(self, obj):
        return obj.status


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        "mpesa_receipt", "tenant", "amount", "source", "status",
        "phone_used", "payer_note", "account_reference", "transaction_time", "created_at",
    )
    list_filter = ("source", "status")
    search_fields = ("mpesa_receipt", "phone_used", "account_reference", "tenant__name", "payer_note")
    readonly_fields = [f.name for f in Payment._meta.fields]

    def has_add_permission(self, request):
        # Payments should only ever be created by verified Daraja callbacks.
        return False
