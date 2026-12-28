from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class PaymentProviderError(Exception):
    """We don't know what happened, or it's our own problem. Try again."""


class PaymentRejected(Exception):
    """The provider clearly refused this request."""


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
