from dataclasses import dataclass
from typing import Protocol


class KycProviderError(Exception):
    """Raised when the KYC provider is unavailable or returns an invalid response."""


@dataclass
class VerificationSession:
    reference: str
    url: str


@dataclass
class VerificationResult:
    provider_status: str
    passed: bool
    failed_step: str | None = None
    id_type: str | None = None
    id_number: str | None = None
    first_name: str | None = None
    last_name: str | None = None


class KycProvider(Protocol):
    def start_verification(
        self,
        reference: str,
        first_name: str,
        last_name: str,
        user_ref: str,
    ) -> VerificationSession: ...

    def get_result(
        self,
        reference: str,
    ) -> VerificationResult | None: ...
