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
        return VerificationResult(
            provider_status="Completed",
            passed=False,
            failed_step=failed_step,
            id_type=id_type,
        )