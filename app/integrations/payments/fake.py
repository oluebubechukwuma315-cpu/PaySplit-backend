import secrets
from datetime import UTC, datetime

from app.integrations.payments.base import (
    Bank,
    PaymentProviderError,
    PaymentRejected,
    ProviderAccount,
    ProviderCustomer,
    ProviderPayment,
    ProviderTransfer,
)

BANKS = [
    Bank(code="058", name="Guaranty Trust Bank"),
    Bank(code="999992", name="OPay Digital Services Limited (OPay)"),
    Bank(code="057", name="Zenith Bank"),
]

# Any other 10-digit number belongs to someone.
UNKNOWN_ACCOUNT = "0000000000"

# Exists, but every transfer to it fails.
FAILING_ACCOUNT = "0000000001"

TRANSFER_FEE = 1_000

# The account number follows it. The database remembers these codes, so
# they must still work after a restart, when our memory is empty.
RECIPIENT = "RCP_fake_"


class FakePaymentProvider:
    """Paystack for offline work and tests. Remembers things in memory.

    down: every call fails before anything happens.
    rejects: creating things is refused.
    unreachable: these methods fail before anything happens.
    lost_answers: these methods do their work, then time out.
    transfer_status: what happens to new transfers.
    """

    def __init__(self):
        self.customers: dict[str, ProviderCustomer] = {}
        self.accounts: dict[str, ProviderAccount] = {}
        self.payments: dict[str, ProviderPayment] = {}
        self.down = False
        self.rejects = False
        self.unreachable: set[str] = set()
        self.lost_answers: set[str] = set()
        self.transfers: dict[str, ProviderTransfer] = {}
        self.transfer_status = "success"
        self.calls: list[str] = []

    def _start(self, method: str) -> None:
        self.calls.append(method)

        if self.down or method in self.unreachable:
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

    def create_recipient(
        self,
        name: str,
        account_number: str,
        bank_code: str,
    ) -> str:
        self._start("create_recipient")

        if self.rejects:
            raise PaymentRejected("Recipient refused")

        self._finish("create_recipient")
        return f"{RECIPIENT}{account_number}"

    def send_transfer(
        self,
        amount: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> str:
        self._start("send_transfer")

        if self.rejects or not recipient_code.startswith(RECIPIENT):
            raise PaymentRejected("Recipient refused")

        # The same reference is the same transfer, never a second one.
        if reference not in self.transfers:
            fails = recipient_code == RECIPIENT + FAILING_ACCOUNT
            self.transfers[reference] = ProviderTransfer(
                reference=reference,
                status="failed" if fails else self.transfer_status,
                amount=amount,
                fee=TRANSFER_FEE,
                currency="NGN",
                transfer_code=f"TRF_{secrets.token_hex(8)}",
                recipient_code=recipient_code,
            )

        self._finish("send_transfer")
        return self.transfers[reference].transfer_code

    def get_transfer(self, reference: str) -> ProviderTransfer | None:
        self._start("get_transfer")
        return self.transfers.get(reference)

    def list_salary_payments(self, since: datetime) -> list[str]:
        self._start("list_salary_payments")
        return [
            payment.reference
            for payment in self.payments.values()
            if payment.status == "success" and payment.paid_at >= since
        ]

    def get_balance(self) -> int:
        self._start("get_balance")
        received = sum(p.amount - p.fee for p in self.payments.values())
        sent = sum(
            t.amount + t.fee
            for t in self.transfers.values()
            if t.status == "success"
        )
        return received - sent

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
