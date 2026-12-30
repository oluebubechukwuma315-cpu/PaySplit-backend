import secrets
from datetime import UTC, datetime

from app.integrations.payments.base import (
    Bank,
    PaymentProviderError,
    PaymentRejected,
    ProviderAccount,
    ProviderCustomer,
    ProviderPayment,
)

BANKS = [
    Bank(code="058", name="Guaranty Trust Bank"),
    Bank(code="999992", name="OPay Digital Services Limited (OPay)"),
    Bank(code="057", name="Zenith Bank"),
]

# Any other 10-digit number belongs to someone.
UNKNOWN_ACCOUNT = "0000000000"


class FakePaymentProvider:
    """Paystack for offline work and tests. Remembers things in memory.

    down: every call fails before anything happens.
    rejects: creating things is refused.
    lost_answers: these methods do their work, then time out.
    """

    def __init__(self):
        self.customers: dict[str, ProviderCustomer] = {}
        self.accounts: dict[str, ProviderAccount] = {}
        self.payments: dict[str, ProviderPayment] = {}
        self.down = False
        self.rejects = False
        self.lost_answers: set[str] = set()
        self.calls: list[str] = []

    def _start(self, method: str) -> None:
        self.calls.append(method)

        if self.down:
            raise PaymentProviderError("Payment provider is unavailable")

    def _finish(self, method: str) -> None:
        if method in self.lost_answers:
            raise PaymentProviderError("Payment provider timed out")

    def create_customer(
        self,
        email: str,
        first_name: str,
        last_name: str,
        phone: str | None,
    ) -> ProviderCustomer:
        self._start("create_customer")

        if self.rejects:
            raise PaymentRejected("Customer refused")

        customer = ProviderCustomer(
            id=str(secrets.randbelow(10**9)),
            code=f"CUS_{secrets.token_hex(8)}",
        )
        self.customers[customer.code] = customer

        self._finish("create_customer")
        return customer

    def find_account(self, customer_id: str) -> ProviderAccount | None:
        self._start("find_account")
        return self.accounts.get(customer_id)

    def create_account(self, customer_code: str) -> ProviderAccount:
        self._start("create_account")

        if self.rejects:
            raise PaymentRejected("Account refused")

        customer = self.customers.get(customer_code)
        if customer is None:
            raise PaymentRejected("Unknown customer")

        account = ProviderAccount(
            id=str(secrets.randbelow(10**9)),
            account_number=f"99{secrets.randbelow(10**8):08d}",
            account_name="PAYSPLIT/TEST USER",
            bank_name="Test Bank",
        )
        self.accounts[customer.id] = account

        self._finish("create_account")
        return account

    def get_payment(self, reference: str) -> ProviderPayment | None:
        self._start("get_payment")
        return self.payments.get(reference)

    def list_banks(self) -> list[Bank]:
        self._start("list_banks")
        return BANKS

    def resolve_account(
        self,
        account_number: str,
        bank_code: str,
    ) -> str | None:
        self._start("resolve_account")

        if self.rejects:
            raise PaymentRejected("Lookup refused")

        if account_number == UNKNOWN_ACCOUNT:
            return None

        return f"TEST PERSON {account_number[-4:]}"

    def receive_payment(
        self,
        account_number: str,
        customer_code: str,
        amount: int,
        **changes,
    ) -> ProviderPayment:
        """Act as if someone paid this amount into the account."""
        details = {
            "reference": f"fake_{secrets.token_hex(10)}",
            "status": "success",
            "amount": amount,
            # Made up: 1%, at most ₦300.
            "fee": min(amount // 100, 30_000),
            "currency": "NGN",
            "channel": "dedicated_nuban",
            "account_number": account_number,
            "customer_code": customer_code,
            "paid_at": datetime.now(UTC),
            **changes,
        }
        payment = ProviderPayment(**details)
        self.payments[payment.reference] = payment

        return payment
