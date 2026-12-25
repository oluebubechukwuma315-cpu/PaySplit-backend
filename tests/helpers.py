"""Shared by the money tests: verified users, logins and signed webhooks."""

import hashlib
import hmac
import json
import threading
import time
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from app.core.security import hash_password
from app.models.destination import Beneficiary, Wallet
from app.models.kyc_verification import KycVerification
from app.models.salary import CollectionAccount
from app.models.split_rule import SplitRule
from app.models.user import User
from app.services import collection_account as collection_account_service
from tests.conftest import TestingSessionLocal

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


def add_rule(db, user, destination, *, bp=None, amount=None, **changes):
    is_wallet = isinstance(destination, Wallet)
    rule = SplitRule(
        user_id=user.id,
        name=destination.name,
        destination_type="wallet" if is_wallet else "beneficiary",
        wallet_id=destination.id if is_wallet else None,
        beneficiary_id=None if is_wallet else destination.id,
        method="fixed" if bp is None else "percentage",
        amount=amount,
        percentage_bp=bp,
        **{"priority": 10, "status": "active", **changes},
    )
    db.add(rule)
    db.commit()
    return rule


def pay(db, provider, user, amount):
    """Someone pays this user. Returns the provider's reference."""
    account = db.scalar(
        select(CollectionAccount).where(CollectionAccount.user_id == user.id)
    )
    if account is None:
        collection_account_service.create_collection_account(db, user)
        return pay(db, provider, user, amount)

    return provider.receive_payment(
        account.account_number, account.provider_customer_code, amount
    ).reference


def at_the_same_moment(*jobs):
    """Run each job in its own thread and session. Returns the results."""
    results = []

    def run(job):
        with TestingSessionLocal() as session:
            results.append(job(session))

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return results
