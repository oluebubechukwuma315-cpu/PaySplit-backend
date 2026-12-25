from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class PaymentProviderError(Exception):
    """We don't know what happened, or it's our own problem. Try again."""


class PaymentRejected(Exception):
    """The provider clearly refused this request."""

    def __init__(self, message: str, code: str = "", status: int = 0):
        super().__init__(message)
        # The provider's own word for it, such as invalid_transfer_recipient.
        self.code = code
        self.status = status


@dataclass
class ProviderCustomer:
    id: str
    code: str


@dataclass
class ProviderAccount:
    id: str
    account_number: str
    account_name: str
    bank_name: str


@dataclass
class ProviderPayment:
    """A payment the provider received. Amounts are in kobo."""

    reference: str
    status: str
    amount: int
    fee: int
    currency: str
    channel: str
    account_number: str | None
    customer_code: str | None
    paid_at: datetime | None


@dataclass
class ProviderTransfer:
    """What the provider says about a transfer we sent. Kobo."""

    reference: str
    status: str
    amount: int
    fee: int
    currency: str
    transfer_code: str
    recipient_code: str


@dataclass
class Bank:
    code: str
    name: str


class PaymentProvider(Protocol):
    def create_customer(
        self,
        email: str,
        first_name: str,
        last_name: str,
        phone: str | None,
    ) -> ProviderCustomer: ...

    def find_account(self, customer_id: str) -> ProviderAccount | None: ...

    def create_account(self, customer_code: str) -> ProviderAccount: ...

    def get_payment(self, reference: str) -> ProviderPayment | None: ...

    def list_banks(self) -> list[Bank]: ...

    def resolve_account(
        self,
        account_number: str,
        bank_code: str,
    ) -> str | None:
        """The account holder's name, or None if there's no such account."""
        ...

    def create_recipient(
        self,
        name: str,
        account_number: str,
        bank_code: str,
    ) -> str:
        """The provider's code for this bank account."""
        ...

    def send_transfer(
        self,
        amount: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> str:
        """Ask for money to be sent. Returns the provider's transfer code.

        That only means "received". Whether it was paid is get_transfer's
        answer.

        PaymentRejected means this recipient can't be paid. Everything
        else is a PaymentProviderError, and it may or may not have been
        sent.
        """
        ...

    def get_transfer(self, reference: str) -> ProviderTransfer | None:
        """None only if the provider says it has never seen it."""
        ...

    def list_salary_payments(self, since: datetime) -> list[str]:
        """References of successful payments into salary accounts."""
        ...

    def get_balance(self) -> int:
        """What the provider holds for us."""
        ...
