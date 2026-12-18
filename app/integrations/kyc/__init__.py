from functools import lru_cache

from app.core.config import settings
from app.integrations.kyc.base import KycProvider
from app.integrations.kyc.fake import FakeKycProvider


@lru_cache
def get_kyc_provider() -> KycProvider:
    if settings.kyc_provider == "fake":
        return FakeKycProvider()

    if settings.kyc_provider == "dojah":
        from app.integrations.kyc.dojah import DojahKycProvider

        return DojahKycProvider()

    raise ValueError(
        f"Unsupported KYC provider: {settings.kyc_provider}"
    )
