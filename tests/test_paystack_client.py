"""The Paystack client, against canned answers.

The answers copy Paystack's published samples. No real call is made.
"""

import json
import logging
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.integrations.payments import paystack
from app.integrations.payments.base import (
    PaymentProviderError,
    PaymentRejected,
)
from app.integrations.payments.paystack import PaystackProvider

KEY = "sk_test_only_for_tests"

ACCOUNT = {
    "bank": {"name": "Test Bank", "id": 24, "slug": "test-bank"},
    "account_name": "PAYSPLIT / PAUL CLARKE",
    "account_number": "9930000737",
    "assigned": True,
    "currency": "NGN",
    "active": True,
    "id": 253,
    "customer": {"id": 1173, "customer_code": "CUS_xnxdt6s1zg1f4nx"},
}

PAYMENT = {
    "id": 4099260516,
    "status": "success",
    "reference": "ref 1/2",
    "amount": 85000000,
    "paid_at": "2026-11-28T09:15:02.000Z",
    "channel": "dedicated_nuban",
    "currency": "NGN",
    "fees": 30000,
    "authorization": {
        "channel": "dedicated_nuban",
        "receiver_bank_account_number": "9930000737",
        "receiver_bank": "Test Bank",
    },
    "customer": {"id": 1173, "customer_code": "CUS_xnxdt6s1zg1f4nx"},
}


class FakePaystackServer:
    def __init__(self, data=None, status_code=200, body=None, error=None):
        self.body = body or {"status": True, "message": "", "data": data}
        self.status_code = status_code
        self.error = error
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status_code, json=self.body)


@pytest.fixture
def connect(monkeypatch):
    monkeypatch.setattr(settings, "paystack_secret_key", KEY)

    def make(*args, **kwargs):
        server = FakePaystackServer(*args, **kwargs)
        return PaystackProvider(httpx.MockTransport(server)), server

    return make


def test_create_customer(connect):
    provider, server = connect(
        {"id": 1173, "customer_code": "CUS_xnxdt6s1zg1f4nx"}
    )

    customer = provider.create_customer("p@example.com", "Paul", "Clarke", None)

    assert (customer.id, customer.code) == ("1173", "CUS_xnxdt6s1zg1f4nx")
    [request] = server.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.paystack.co/customer"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content)["email"] == "p@example.com"


def test_create_account(connect):
    provider, server = connect(ACCOUNT)

    account = provider.create_account("CUS_xnxdt6s1zg1f4nx")

    assert account.id == "253"
    assert account.account_number == "9930000737"
    assert account.bank_name == "Test Bank"
    assert json.loads(server.requests[0].content) == {
        "customer": "CUS_xnxdt6s1zg1f4nx",
        "preferred_bank": "test-bank",
    }


def test_find_account(connect):
    provider, server = connect([ACCOUNT])

    assert provider.find_account("1173").account_number == "9930000737"
    assert server.requests[0].url.params["customer"] == "1173"


@pytest.mark.parametrize(
    "accounts",
    [
        [],
        [{**ACCOUNT, "active": False}],
        [{**ACCOUNT, "currency": "GHS"}],
        [{**ACCOUNT, "customer": {"id": 9}}],
    ],
    ids=["none", "inactive", "wrong currency", "someone else's"],
)
def test_find_account_skips_accounts_we_cannot_use(connect, accounts):
    provider, _ = connect(accounts)

    assert provider.find_account("1173") is None


def test_get_payment(connect):
    provider, server = connect(PAYMENT)

    payment = provider.get_payment("ref 1/2")

    assert payment.amount == 85000000
    assert payment.fee == 30000
    assert payment.account_number == "9930000737"
    assert payment.customer_code == "CUS_xnxdt6s1zg1f4nx"
    assert payment.paid_at == datetime(2026, 11, 28, 9, 15, 2, tzinfo=UTC)
    # The reference can't change which address we call.
    assert server.requests[0].url.raw_path == (
        b"/transaction/verify/ref%201%2F2"
    )


def test_a_card_payment_has_no_receiving_account(connect):
    provider, _ = connect(
        {**PAYMENT, "channel": "card", "authorization": {}, "fees": None}
    )

    payment = provider.get_payment("ref 1/2")

    assert payment.account_number is None
    assert payment.fee == 0


@pytest.mark.parametrize("status_code", [400, 404])
def test_an_unknown_payment_is_none(connect, status_code):
    provider, _ = connect(
        status_code=status_code,
        body={"status": False, "message": "Transaction reference not found."},
    )

    assert provider.get_payment("ref 1/2") is None


@pytest.mark.parametrize(
    "answer",
    [
        {"error": httpx.ReadTimeout("slow")},
        {"error": httpx.ConnectError("down")},
        {"status_code": 500},
        {"status_code": 302},
        {"status_code": 401},
        {"status_code": 429},
        {
            "status_code": 400,
            "body": {"status": False, "message": "Invalid key"},
        },
        {"body": {"status": False, "message": "No", "data": None}},
        {"body": ["not", "an", "object"]},
        {"data": None},
        {"data": {**PAYMENT, "amount": "85000000"}},
        {"data": {**PAYMENT, "amount": 850000.5}},
        {"data": {**PAYMENT, "amount": True}},
        {"data": {**PAYMENT, "reference": "another"}},
        {"data": {**PAYMENT, "paid_at": "yesterday"}},
    ],
    ids=str,
)
def test_unclear_answers_mean_try_again(connect, answer):
    provider, _ = connect(**answer)

    with pytest.raises(PaymentProviderError):
        provider.get_payment("ref 1/2")


def test_a_clear_refusal(connect):
    provider, _ = connect(
        status_code=400,
        body={"status": False, "message": "Dedicated NUBAN is not available"},
    )

    with pytest.raises(PaymentRejected):
        provider.create_account("CUS_xnxdt6s1zg1f4nx")


def test_nothing_private_is_logged(connect, caplog):
    provider, _ = connect(
        status_code=400,
        body={"status": False, "message": "p@example.com is not allowed"},
    )

    with caplog.at_level(logging.INFO), pytest.raises(PaymentRejected):
        provider.create_customer("p@example.com", "Paul", "Clarke", None)

    assert "status=400" in caplog.text
    assert "p@example.com" not in caplog.text
    assert KEY not in caplog.text


# --------------------------------------------------
# BANKS
# --------------------------------------------------

def bank(name, code, **changes):
    return {
        "name": name,
        "code": code,
        "active": True,
        "supports_transfer": True,
        **changes,
    }


def test_only_banks_we_can_pay(connect):
    provider, server = connect(
        [
            bank("Zenith Bank", "057"),
            bank("Prospa ", "50739"),
            bank("Goodnews", "50739"),
            bank("ATBU MFB", "1", supports_transfer=False),
            bank("Closed", "2", active=False),
        ]
    )

    banks = [(b.code, b.name) for b in provider.list_banks()]

    assert banks == [("50739", "Prospa / Goodnews"), ("057", "Zenith Bank")]
    assert dict(server.requests[0].url.params) == {
        "country": "nigeria",
        "currency": "NGN",
    }


def test_banks_are_kept_for_a_day(connect, monkeypatch):
    now = 1_000.0
    monkeypatch.setattr(paystack.time, "monotonic", lambda: now)
    provider, server = connect([bank("Zenith Bank", "057")])

    provider.list_banks()
    now += 24 * 60 * 60 - 1
    provider.list_banks()
    assert len(server.requests) == 1

    now += 1
    provider.list_banks()
    assert len(server.requests) == 2


def test_resolve_account(connect):
    provider, server = connect(
        {"account_number": "0022728151", "account_name": "WES GIBBONS"}
    )

    assert provider.resolve_account("0022728151", "063") == "WES GIBBONS"
    # Leading zeros must survive.
    assert dict(server.requests[0].url.params) == {
        "account_number": "0022728151",
        "bank_code": "063",
    }


@pytest.mark.parametrize(
    ("status_code", "message"),
    [
        (
            422,
            "Could not resolve account name. Check parameters or try again.",
        ),
        (404, "Entity not found"),
    ],
)
def test_an_unknown_account_is_none(connect, status_code, message):
    provider, _ = connect(
        status_code=status_code, body={"status": False, "message": message}
    )

    assert provider.resolve_account("0022728151", "063") is None


def test_another_accounts_name_is_not_used(connect):
    provider, _ = connect(
        {"account_number": "9999999999", "account_name": "SOMEONE ELSE"}
    )

    with pytest.raises(PaymentProviderError):
        provider.resolve_account("0022728151", "063")


def test_a_failed_lookup_does_not_log_the_account(connect, caplog):
    provider, _ = connect(status_code=500)

    with caplog.at_level(logging.INFO), pytest.raises(PaymentProviderError):
        provider.resolve_account("0022728151", "063")

    assert "/bank/resolve" in caplog.text
    assert "0022728151" not in caplog.text


# --------------------------------------------------
# SETTINGS
# --------------------------------------------------

def make_settings(**values):
    return Settings(
        _env_file=None,
        secret_key="x" * 32,
        database_url="postgresql://unused",
        **values,
    )


def test_paystack_needs_a_key():
    with pytest.raises(ValidationError, match="PAYSTACK_SECRET_KEY"):
        make_settings(payment_provider="paystack", paystack_secret_key=" ")


def test_live_keys_are_refused_locally():
    with pytest.raises(ValidationError, match="live Paystack key"):
        make_settings(app_env="local", paystack_secret_key="sk_live_x")


def test_the_fake_is_refused_in_production():
    with pytest.raises(ValidationError, match="can't be fake"):
        make_settings(app_env="production", payment_provider="fake")


def test_a_test_key_is_fine():
    made = make_settings(
        payment_provider="paystack", paystack_secret_key="sk_test_x"
    )

    assert made.payment_provider == "paystack"
