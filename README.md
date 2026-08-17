# RentTrack — House Rent Management with M-Pesa Daraja

A Django (server-rendered templates, no separate frontend framework) house/rental
management system built to solve one specific problem: **caretakers currently rely
on tenants forwarding M-Pesa SMS messages as proof of payment, and those messages
can be edited or forged.**

RentTrack removes the human middle-step entirely. Payments are only ever recorded
from a verified Safaricom Daraja callback — never typed in, never pasted from a
screenshot. The `mpesa_receipt` field is unique and only ever set by Safaricom.

## What's included

- **Tenants, Units, Properties, Caretakers** data model
- **STK Push** — caretaker (or tenant, if you expose it) triggers a PIN prompt
  directly on the tenant's phone from the dashboard
- **C2B Validation/Confirmation** — catches payments made directly to your
  paybill/till (agent, M-Pesa menu) without going through the app, matched to a
  tenant automatically via their account reference
- **Caretaker dashboard** — live per-tenant status: full / partial / unpaid, for
  the current month, pulled from real Payment rows, not messages
- **Tenant self-service dashboard** (`/my/dashboard/`) — tenants log in with
  their own account, see their own balance, and pay (full or partial) straight
  from the page via STK push. The page auto-polls after a payment is submitted
  and updates the moment Safaricom's callback lands, no page refresh needed.
- **Django admin** — Payment rows are read-only in admin (no add permission) to
  reinforce that they can only come from Safaricom
- **Audit trail** — every callback payload is stored in `raw_callback` (JSON) for
  dispute resolution

## Project layout

```
core/                  Django project (settings, root urls)
rentals/                
  models.py             Property, Caretaker, Unit, Tenant, RentPeriod, Payment
  daraja.py              Daraja API client: OAuth token, STK push, C2B registration
  views.py               Dashboard, tenant detail, STK trigger, Daraja callback handlers
  urls.py
  admin.py
  templates/rentals/     Django templates (base, login, dashboard, tenant_detail)
  management/commands/seed_demo.py   Demo data seeder
```

## Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# edit .env with your Daraja sandbox/production credentials

python manage.py migrate
python manage.py seed_demo        # optional: creates demo property/tenants + login
python manage.py createsuperuser  # for /admin/
python manage.py runserver
```

Demo logins (if you ran `seed_demo`):
- Caretaker: **caretaker / caretaker123** → lands on `/dashboard/`
- Tenants: **tenant_a1 / tenant123**, **tenant_a2 / tenant123**, **tenant_b1 / tenant123**, **tenant_b2 / tenant123** → land on `/my/dashboard/`

Login is role-aware: the same `/login/` form sends caretakers to `/dashboard/`
and tenants to `/my/dashboard/` automatically, based on whether the logged-in
user has a `Caretaker` or `Tenant` profile attached.

## Connecting real M-Pesa (Daraja)

1. Create an app at https://developer.safaricom.co.ke and get your
   Consumer Key/Secret (sandbox first).
2. For STK Push you also need the shortcode + Lipa Na M-Pesa Online passkey
   Safaricom gives you for that shortcode.
3. Set `MPESA_CALLBACK_BASE_URL` to a **publicly reachable HTTPS URL**
   (use ngrok while developing locally) — Safaricom calls back to:
   - `POST /mpesa/stk-callback/` after an STK push attempt
   - `POST /mpesa/c2b/validation/` and `POST /mpesa/c2b/confirmation/` for
     direct paybill/till payments
4. Register your C2B URLs once (only needed if tenants may pay directly via
   paybill/till outside the app):
   ```bash
   python manage.py shell -c "from rentals.daraja import register_c2b_urls; print(register_c2b_urls())"
   ```
5. Go live: switch `MPESA_ENV=production` and use your production shortcode,
   passkey, and app credentials once Safaricom approves your Go-Live request.

## Handling payments from a different phone (e.g. a parent paying)

Payments are matched to a tenant by `account_reference` (their unit code),
**never** by phone number, so this already works for direct paybill/till
payments — whoever pays just needs to enter the right account number.

For in-app STK push, both the tenant dashboard and the caretaker's "Send STK
push" form let you type in a different phone to charge (with an optional
note like "Paid by my mother"). The prompt goes to that number, but the
payment still records against the right tenant. `Payment.phone_used` always
stores whichever number actually confirmed the payment (straight from
Safaricom's callback — never edited by hand), so you always have an accurate
record of who really paid, even when it wasn't the tenant.

## Notes on the account_reference / BillRefNumber matching

Each `Tenant.account_reference` (e.g. their unit label, `B1`) is what they type
as the M-Pesa account number when paying the paybill directly, and what the app
sends as `AccountReference` on STK push. The C2B confirmation handler matches
incoming payments to a tenant by this field. If Safaricom ever passes a
reference that doesn't match a tenant, the payment is still recorded (money is
never silently dropped) but flagged with `result_desc = "Unmatched account
reference — needs manual review"` for the caretaker to sort out in admin.

## Creating tenant logins in production

`seed_demo` shows the pattern: create a `User`, set a password, then create or
update the `Tenant` row with `user=that_user`. In a real deployment you'll
probably want the caretaker to generate a one-time signup link or PIN per
tenant (e.g. sent by SMS) rather than setting passwords directly — the model
already supports either approach since `Tenant.user` is just a nullable FK.

## Extending

- Add a tenant signup/invite flow (SMS a one-time link) instead of caretaker-
  assigned passwords.
- Add SMS/WhatsApp notifications to the caretaker on successful payment
  (Africa's Talking or similar) instead of requiring them to check the dashboard.
- Add a monthly cron/management command to auto-create the next `RentPeriod`
  for every active tenant ahead of the due date.
