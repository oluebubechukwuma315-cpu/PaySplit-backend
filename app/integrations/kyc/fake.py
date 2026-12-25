from typing import Literal
from uuid import UUID

from app.integrations.kyc.base import (
    KycProviderError,
    VerificationResult,
    VerificationSession,
)


class FakeKycProvider:
    def __init__(self):
        self.sessions = {}
        self.results = {}
        self.down = False
        self.calls = 0

    def start_verification(
        self,
        reference: str,
        first_name: str,
        last_name: str,
        user_ref: str,
    ) -> VerificationSession:
        self.calls += 1

        if self.down:
            raise KycProviderError("KYC provider is unavailable")

        self.sessions[reference] = {
            "reference": reference,
            "first_name": first_name,
            "last_name": last_name,
            "user_ref": user_ref,
        }

        return VerificationSession(
            reference=reference,
            url=f"https://fake-kyc.local/verify/{reference}",
        )

    def get_result(self, reference: str) -> VerificationResult | None:
        self.calls += 1

        if self.down:
            raise KycProviderError("KYC provider is unavailable")

        return self.results.get(reference)

    def complete(
        self,
        reference: str,
        outcome: Literal["passed", "failed"],
    ) -> VerificationResult:
        """Act as if the user finished Dojah's pages for this session.

        Raises KeyError if this fake never started the session.
        """
        session = self.sessions[reference]

        if outcome == "passed":
            # Same synthetic BVN for the same user every time, so the
            # one-account-per-identity rule still works in local demos.
            user_number = UUID(session["user_ref"]).int
            result = self.passed_result(
                id_number=str(user_number % 100_000_000_000).zfill(11),
                first_name=session["first_name"],
                last_name=session["last_name"],
            )
        else:
            result = self.failed_result(failed_step="selfie")

        self.results[reference] = result

        return result

    @staticmethod
    def passed_result(
        id_number: str,
        first_name: str,
        last_name: str,
        id_type: str = "BVN",
    ) -> VerificationResult:
        return VerificationResult(
            provider_status="Completed",
            passed=True,
            id_type=id_type,
            id_number=id_number,
            first_name=first_name,
            last_name=last_name,
        )

    @staticmethod
    def failed_result(
        failed_step: str = "selfie",
        id_type: str = "BVN",
    ) -> VerificationResult:
        # Dojah reports a failed check as "Failed" (seen in the sandbox).
        return VerificationResult(
            provider_status="Failed",
            passed=False,
            failed_step=failed_step,
            id_type=id_type,
        )
