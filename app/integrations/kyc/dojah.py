import hashlib
import hmac
import logging

import httpx

from app.core.config import settings
from app.integrations.kyc.base import (
    KycProviderError,
    VerificationResult,
    VerificationSession,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Webhook signature verification
# ---------------------------------------------------------------------------

def signature_is_valid(
    secret: str,
    raw_body: bytes,
    signature: str,
) -> bool:
    expected = hmac.new(
        secret.encode(),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected, signature)


# ---------------------------------------------------------------------------
# Dojah result parsing
# ---------------------------------------------------------------------------

def parse_result(entity: dict) -> VerificationResult:
    data = entity.get("data")

    if not isinstance(data, dict):
        data = {}

    failed_step = None

    for step, details in data.items():
        if (
            not isinstance(details, dict)
            or details.get("status") is not True
        ):
            failed_step = step
            break

    government = data.get("government_data") or {}

    if not isinstance(government, dict):
        government = {}

    government_data = government.get("data") or {}

    if not isinstance(government_data, dict):
        government_data = {}

    bvn_data = government_data.get("bvn") or {}

    if not isinstance(bvn_data, dict):
        bvn_data = {}

    government_record = bvn_data.get("entity") or {}

    if not isinstance(government_record, dict):
        government_record = {}

    required_steps = {"government_data", "selfie"}

    steps_passed = (
        required_steps.issubset(data)
        and all(
            isinstance(details, dict)
            and details.get("status") is True
            for details in data.values()
        )
    )

    passed = (
        entity.get("verification_status") == "Completed"
        and entity.get("status") is True
        and steps_passed
    )

    return VerificationResult(
        provider_status=entity.get(
            "verification_status",
            "Unknown",
        ),
        passed=passed,
        failed_step=failed_step,
        id_type=entity.get("id_type"),
        id_number=government_record.get("bvn"),
        first_name=government_record.get("first_name"),
        last_name=government_record.get("last_name"),
    )


# ---------------------------------------------------------------------------
# Dojah provider
# ---------------------------------------------------------------------------

class DojahKycProvider:
    def __init__(self):
        self.client = httpx.Client(
            base_url=settings.dojah_base_url,
            timeout=settings.kyc_timeout_seconds,
            follow_redirects=False,
            headers={
                "AppId": settings.dojah_app_id,
                "Authorization": settings.dojah_secret_key,
            },
        )

    def _request(
        self,
        method: str,
        path: str,
        **kwargs,
    ) -> dict | None:
        try:
            response = self.client.request(
                method,
                path,
                **kwargs,
            )

            # Dojah uses this response for unknown verification references.
            if response.status_code == 404:
                try:
                    body = response.json()
                except ValueError:
                    body = None

                if body == {"error": "Verification not found"}:
                    return None

            response.raise_for_status()

            body = response.json()

            if not isinstance(body, dict):
                raise KycProviderError(
                    "Invalid response from KYC provider"
                )

            entity = body.get("entity")

            if not isinstance(entity, dict):
                raise KycProviderError(
                    "Invalid response from KYC provider"
                )

            return entity

        except httpx.HTTPStatusError as exc:
            # Never log provider response bodies or identity information.
            logger.error(
                "Dojah request rejected: method=%s path=%s status=%s",
                method,
                path,
                exc.response.status_code,
            )

            raise KycProviderError(
                "KYC provider request failed"
            ) from None

        except (httpx.HTTPError, ValueError) as exc:
            # Log only the exception type, never its message or request URL.
            logger.error(
                "Dojah request failed: method=%s path=%s error_type=%s",
                method,
                path,
                type(exc).__name__,
            )

            raise KycProviderError(
                "KYC provider request failed"
            ) from None

    # -----------------------------------------------------------------------
    # Start verification
    # -----------------------------------------------------------------------

    def start_verification(
        self,
        reference: str,
        first_name: str,
        last_name: str,
        user_ref: str,
    ) -> VerificationSession:

        entity = self._request(
            "POST",
            "/api/v1/kyc/verification/initiate",
            json={
                "widget_id": settings.dojah_widget_id,
                "reference_id": reference,
                "first_name": first_name,
                "last_name": last_name,
                "metadata": {
                    "user_id": user_ref,
                },
            },
        )

        if (
            entity is None
            or entity.get("reference_id") != reference
            or not entity.get("ucode")
        ):
            raise KycProviderError(
                "Invalid verification session response"
            )

        return VerificationSession(
            reference=reference,
            url=(
                f"{settings.dojah_hosted_url}"
                f"{entity['ucode']}"
            ),
        )

    # -----------------------------------------------------------------------
    # Fetch verification result
    # -----------------------------------------------------------------------

    def get_result(
        self,
        reference: str,
    ) -> VerificationResult | None:

        entity = self._request(
            "GET",
            "/api/v1/kyc/verification",
            params={
                "reference_id": reference,
            },
        )

        if entity is None:
            return None

        if entity.get("reference_id") != reference:
            raise KycProviderError(
                "Verification reference mismatch"
            )

        return parse_result(entity)
