from datetime import date
from django.utils import timezone

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from rentals.models import Caretaker, Property, Unit, Tenant, RentPeriod, Payment


class Command(BaseCommand):
    help = "Seed the database with a demo property, caretaker login, units, tenants and one sample payment."

    def handle(self, *args, **options):
        user, created = User.objects.get_or_create(
            username="caretaker",
            defaults={"first_name": "John", "last_name": "Mwangi", "is_staff": True},
        )
        if created:
            user.set_password("caretaker123")
            user.save()
            self.stdout.write(self.style.SUCCESS("Created caretaker login: caretaker / caretaker123"))

        caretaker, _ = Caretaker.objects.get_or_create(user=user, defaults={"phone": "254712345678"})

        prop, _ = Property.objects.get_or_create(
            name="Greenview Apartments",
            defaults={
                "location": "Emali, Makueni County",
                "owner_name": "Demo Landlord",
                "paybill_or_till": "832897",
                "is_till": False,
            },
        )
        caretaker.properties.add(prop)

        units_data = [("A1", 8000), ("A2", 8000), ("B1", 6500), ("B2", 6500)]
        tenants_data = [
            ("A1", "Grace Wambui", "254701111111"),
            ("A2", "Peter Otieno", "254702222222"),
            ("B1", "Mary Achieng", "254703333333"),
            ("B2", "Samuel Kiptoo", "254704444444"),
        ]

        units = {}
        for label, rent in units_data:
            unit, _ = Unit.objects.get_or_create(
                property=prop, label=label, defaults={"monthly_rent": rent, "is_occupied": True}
            )
            units[label] = unit

        today = date.today()
        month = date(today.year, today.month, 1)

        for label, name, phone in tenants_data:
            username = f"tenant_{label.lower()}"
            tenant_user, tu_created = User.objects.get_or_create(
                username=username,
                defaults={"first_name": name.split()[0], "last_name": name.split()[-1]},
            )
            if tu_created:
                tenant_user.set_password("tenant123")
                tenant_user.save()
                self.stdout.write(self.style.SUCCESS(f"Created tenant login: {username} / tenant123 ({name})"))

            tenant, _ = Tenant.objects.get_or_create(
                phone=phone,
                defaults={"name": name, "unit": units[label], "account_reference": label, "user": tenant_user},
            )
            if tenant.user_id is None:
                tenant.user = tenant_user
                tenant.save()
            period, _ = RentPeriod.objects.get_or_create(
                tenant=tenant, month=month,
                defaults={"amount_due": units[label].monthly_rent, "due_date": month},
            )

        # One example of a full payment and one of a partial payment, to show
        # both states on the dashboard without waiting for real M-Pesa traffic.
        grace = Tenant.objects.get(phone="254701111111")
        grace_period = RentPeriod.objects.get(tenant=grace, month=month)
        if not grace_period.payments.exists():
            Payment.objects.create(
                tenant=grace, rent_period=grace_period, property=prop,
                amount=grace_period.amount_due, phone_used=grace.phone,
                account_reference=grace.account_reference,
                mpesa_receipt="SFC1DEMO01", source=Payment.SOURCE_C2B,
                status=Payment.STATUS_SUCCESS, transaction_time=timezone.now(),
                result_desc="Demo seed payment (full)",
            )

        peter = Tenant.objects.get(phone="254702222222")
        peter_period = RentPeriod.objects.get(tenant=peter, month=month)
        if not peter_period.payments.exists():
            Payment.objects.create(
                tenant=peter, rent_period=peter_period, property=prop,
                amount=3000, phone_used=peter.phone,
                account_reference=peter.account_reference,
                mpesa_receipt="SFC1DEMO02", source=Payment.SOURCE_C2B,
                status=Payment.STATUS_SUCCESS, transaction_time=timezone.now(),
                result_desc="Demo seed payment (partial)",
            )

        self.stdout.write(self.style.SUCCESS("Demo data ready. Log in as caretaker / caretaker123"))
