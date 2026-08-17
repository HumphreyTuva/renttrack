"""
Safaricom Daraja API client.

Handles OAuth token generation, STK Push (Lipa na M-Pesa Online), and C2B
URL registration. Callback handling lives in views.py — this module only
talks *to* Safaricom, never trusts anything coming *from* the tenant.

Set these in your environment / .env (see .env.example):
    MPESA_ENV=sandbox            # or "production"
    MPESA_CONSUMER_KEY=...
    MPESA_CONSUMER_SECRET=...
    MPESA_SHORTCODE=174379       # paybill or till number
    MPESA_PASSKEY=...            # Lipa na Mpesa Online passkey
    MPESA_CALLBACK_BASE_URL=https://yourdomain.com
"""
import base64
import datetime
from urllib.parse import urlencode

import requests
from django.conf import settings

BASE_URLS = {
    "sandbox": "https://sandbox.safaricom.co.ke",
    "production": "https://api.safaricom.co.ke",
}


class DarajaError(Exception):
    pass


def _base_url():
    return BASE_URLS.get(settings.MPESA_ENV, BASE_URLS["sandbox"])


def get_access_token():
    url = f"{_base_url()}/oauth/v1/generate?grant_type=client_credentials"
    resp = requests.get(
        url,
        auth=(settings.MPESA_CONSUMER_KEY, settings.MPESA_CONSUMER_SECRET),
        timeout=30,
    )
    if resp.status_code != 200:
        raise DarajaError(f"Failed to get access token: {resp.status_code} {resp.text}")
    return resp.json()["access_token"]


def _password_and_timestamp():
    timestamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    raw = f"{settings.MPESA_SHORTCODE}{settings.MPESA_PASSKEY}{timestamp}"
    password = base64.b64encode(raw.encode()).decode()
    return password, timestamp


def normalize_phone(phone: str) -> str:
    """Convert 07xx / +254xx / 254xx into the 2547xxxxxxxx format Daraja expects."""
    phone = phone.strip().replace(" ", "").replace("+", "")
    if phone.startswith("0"):
        phone = "254" + phone[1:]
    elif phone.startswith("7") or phone.startswith("1"):
        phone = "254" + phone
    return phone


def callback_url(path: str) -> str:
    base_url = settings.MPESA_CALLBACK_BASE_URL.rstrip("/")
    if not base_url:
        raise DarajaError("MPESA_CALLBACK_BASE_URL must be set before using Daraja callbacks.")

    url = f"{base_url}/{path.lstrip('/')}"
    if settings.MPESA_CALLBACK_TOKEN:
        url = f"{url}?{urlencode({'token': settings.MPESA_CALLBACK_TOKEN})}"
    return url


def stk_push(phone, amount, account_reference, transaction_desc="Rent payment"):
    """
    Trigger an STK push prompt on the tenant's phone.
    Returns the Daraja response dict, which includes CheckoutRequestID —
    store that on your pending Payment row so you can match the callback.
    """
    token = get_access_token()
    password, timestamp = _password_and_timestamp()
    url = f"{_base_url()}/mpesa/stkpush/v1/processrequest"

    payload = {
        "BusinessShortCode": settings.MPESA_SHORTCODE,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline" if not settings.MPESA_IS_TILL else "CustomerBuyGoodsOnline",
        "Amount": int(amount),
        "PartyA": normalize_phone(phone),
        "PartyB": settings.MPESA_SHORTCODE,
        "PhoneNumber": normalize_phone(phone),
        "CallBackURL": callback_url("/mpesa/stk-callback/"),
        "AccountReference": account_reference[:12],
        "TransactionDesc": transaction_desc[:13],
    }
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.post(url, json=payload, headers=headers, timeout=30)
    data = resp.json()
    if resp.status_code != 200:
        raise DarajaError(f"STK push failed: {data}")
    return data


def register_c2b_urls():
    """
    One-off call (run manually / via a management command) to tell Safaricom
    where to send Validation and Confirmation pushes for direct paybill/till
    payments that don't go through STK push.
    """
    token = get_access_token()
    url = f"{_base_url()}/mpesa/c2b/v1/registerurl"
    payload = {
        "ShortCode": settings.MPESA_SHORTCODE,
        "ResponseType": "Completed",
        "ConfirmationURL": callback_url("/mpesa/c2b/confirmation/"),
        "ValidationURL": callback_url("/mpesa/c2b/validation/"),
    }
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.post(url, json=payload, headers=headers, timeout=30)
    return resp.json()
