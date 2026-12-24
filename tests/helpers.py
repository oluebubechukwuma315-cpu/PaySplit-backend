"""Shared by the money tests: verified users, logins and signed webhooks."""

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from uuid import uuid4

from app.core.security import hash_password
from app.models.destination import Beneficiary, Wallet
from app.models.kyc_verification import KycVerification
from app.models.user import User

PASSWORD = "Salary123"
# Hashing is slow on purpose, so do it once.
PASSWORD_HASH = hash_password(PASSWORD)

API_KEY = "sk_test_only_for_tests"
WEBHOOK_SECRET = "whsec_only_for_tests"
WEBHOOK_URL = "/api/v1/webhooks/paystack"


def create_user(db, verified=True):
    user = User(
        first_name="Paul",
        last_name="Clarke",
        email=f"salary_{uuid4().hex[:12]}@example.com",
        password_hash=PASSWORD_HASH,
        role="user",
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    db.flush()

    if verified:
        db.add(KycVerification(user_id=user.id, status="approved"))

    db.commit()
    return user


def login(client, user):
    response = client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def sign(key, message):
    return hmac.new(key.encode(), message, hashlib.sha512).hexdigest()


def old_header(body, key=API_KEY):
    return {"x-paystack-signature": sign(key, body)}


def new_header(body, secret=WEBHOOK_SECRET, age=0):
    sent_at = str(int(time.time()) - age)
    signature = sign(secret, sent_at.encode() + b"." + body)
    return {"paystack-signature": f"t={sent_at},v1=key_1:{signature}"}


def webhook_body(reference, event="charge.success", **data):
    return json.dumps(
        {"event": event, "data": {"reference": reference, **data}}
    ).encode()


def add_wallet(db, user, name="Rent"):
    wallet = Wallet(
        user_id=user.id, name=name, category="rent", accent_color="green"
    )
    db.add(wallet)
    db.commit()
    return wallet


def add_beneficiary(db, user, name="Mum"):
    beneficiary = Beneficiary(
        user_id=user.id,
        name=name,
        category="family",
        bank_code="057",
        bank_name="Zenith Bank",
        account_number=str(uuid4().int)[:10],
        account_name="FUNKE ADEBAYO",
    )
    db.add(beneficiary)
    db.commit()
    return beneficiary
