import logging
import time
from datetime import datetime
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.integrations.payments.base import (
    Bank,
    PaymentProviderError,
    PaymentRejected,
    ProviderAccount,
    ProviderCustomer,
    ProviderPayment,
)

logger = logging.getLogger(__name__)

# Our key or our traffic is the problem, not this customer or payment.
OUR_PROBLEM = {401, 403, 408, 429}

# How Paystack words "no such thing", in lowercase.
NOT_FOUND = ("not found", "could not resolve")

BANK_LIST_SECONDS = 24 * 60 * 60


class NotFound(PaymentRejected):
    """Paystack says it doesn't know this item."""


# ---------------------------------------------------------------------------
# Reading Paystack's answers
# ---------------------------------------------------------------------------

def parse_account(data: dict) -> ProviderAccount:
    return ProviderAccount(
        id=str(data["id"]),
        account_number=str(data["account_number"]),
        account_name=str(data["account_name"]),
        bank_name=str(data["bank"]["name"]),
    )


def parse_payment(data: dict) -> ProviderPayment:
    amount = data["amount"]
    fee = data.get("fees") or 0

    if type(amount) is not int or type(fee) is not int:
        raise ValueError("Amounts must be whole kobo.")

    authorization = data.get("authorization") or {}
    customer = data.get("customer") or {}
    paid_at = data.get("paid_at")

    return ProviderPayment(
        reference=data["reference"],
        status=data["status"],
        amount=amount,
        fee=fee,
        currency=data["currency"],
        channel=data["channel"],
        account_number=authorization.get("receiver_bank_account_number"),
        customer_code=customer.get("customer_code"),
        paid_at=datetime.fromisoformat(paid_at) if paid_at else None,
    )


def parse_banks(data: list[dict]) -> list[Bank]:
    """Banks we can send money to, one for each code."""
    names: dict[str, list[str]] = {}

    for bank in data:
        # Some listed banks can't receive transfers. A payout would fail.
        if bank["active"] is True and bank["supports_transfer"] is True:
            names.setdefault(str(bank["code"]), []).append(
                bank["name"].strip()
            )

    # A few banks share a code. Show both names, so users find theirs.
    banks = [
        Bank(code=code, name=" / ".join(same_code))
        for code, same_code in names.items()
    ]
    return sorted(banks, key=lambda bank: bank.name.casefold())


def raise_for_refusal(response: httpx.Response) -> None:
    """Sort a 4xx answer into not found, our problem, or refused."""
    try:
        body = response.json()
    except ValueError:
        body = {}

    message = str(body.get("message", "")).lower()

    if response.status_code in (400, 404, 422) and any(
        words in message for words in NOT_FOUND
    ):
        raise NotFound("Not found")

    # Paystack can answer 400, not only 401, when the key is wrong.
    if response.status_code in OUR_PROBLEM or "invalid key" in message:
        raise PaymentProviderError("Paystack did not accept our key or rate")

    raise PaymentRejected(f"Paystack answered {response.status_code}")


# ---------------------------------------------------------------------------
# Paystack provider
# ---------------------------------------------------------------------------

class PaystackProvider:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url=settings.paystack_base_url,
            timeout=settings.paystack_timeout_seconds,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {settings.paystack_secret_key}",
            },
            transport=transport,
        )
        self.banks: list[Bank] = []
        self.banks_expire_at = 0.0

    def _request(self, method: str, path: str, parse, **kwargs):
        """Call Paystack and hand its `data` to parse.

        Logs the path and status only, never a body or the key.
        """
        try:
            response = self.client.request(method, path, **kwargs)

            if 400 <= response.status_code < 500:
                raise_for_refusal(response)

            response.raise_for_status()
            body = response.json()

            if body["status"] is not True:
                raise ValueError("Paystack reported a failure.")

            return parse(body["data"])

        except NotFound:
            raise

        except (PaymentRejected, PaymentProviderError):
            logger.error(
                "Paystack refused: method=%s path=%s status=%s",
                method,
                path,
                response.status_code,
            )
            raise

        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            logger.error(
                "Paystack request failed: method=%s path=%s error_type=%s",
                method,
                path,
                type(exc).__name__,
            )
            raise PaymentProviderError("Paystack request failed") from None

    def create_customer(
        self,
        email: str,
        first_name: str,
        last_name: str,
        phone: str | None,
    ) -> ProviderCustomer:
        return self._request(
            "POST",
            "/customer",
            lambda data: ProviderCustomer(
                id=str(data["id"]),
                code=data["customer_code"],
            ),
            json={
                "email": email,
                "first_name": first_name,
                "last_name": last_name,
                "phone": phone,
            },
        )

    def find_account(self, customer_id: str) -> ProviderAccount | None:
        def first_active(accounts: list[dict]) -> ProviderAccount | None:
            for account in accounts:
                # Don't rely on Paystack's filter: a wrong account here
                # would send one person's salary to another.
                if (
                    account["active"] is True
                    and account["currency"] == "NGN"
                    and str(account["customer"]["id"]) == customer_id
                ):
                    return parse_account(account)
            return None

        try:
            return self._request(
                "GET",
                "/dedicated_account",
                first_active,
                params={"customer": customer_id, "currency": "NGN"},
            )
        except NotFound:
            return None

    def create_account(self, customer_code: str) -> ProviderAccount:
        return self._request(
            "POST",
            "/dedicated_account",
            parse_account,
            json={
                "customer": customer_code,
                "preferred_bank": settings.paystack_account_bank,
            },
        )

    def get_payment(self, reference: str) -> ProviderPayment | None:
        try:
            payment = self._request(
                "GET",
                f"/transaction/verify/{quote(reference, safe='')}",
                parse_payment,
            )
        except NotFound:
            return None

        if payment.reference != reference:
            raise PaymentProviderError("Payment reference mismatch")

        return payment

    def list_banks(self) -> list[Bank]:
        """Paystack's banks change rarely, so keep them for a day."""
        if time.monotonic() >= self.banks_expire_at or not self.banks:
            self.banks = self._request(
                "GET",
                "/bank",
                parse_banks,
                params={"country": "nigeria", "currency": "NGN"},
            )
            self.banks_expire_at = time.monotonic() + BANK_LIST_SECONDS

        return self.banks

    def resolve_account(
        self,
        account_number: str,
        bank_code: str,
    ) -> str | None:
        def read_name(data: dict) -> str:
            if data["account_number"] != account_number:
                raise ValueError("Paystack answered for another account.")
            return data["account_name"].strip()

        try:
            return self._request(
                "GET",
                "/bank/resolve",
                read_name,
                params={
                    "account_number": account_number,
                    "bank_code": bank_code,
                },
            )
        except NotFound:
            return None
