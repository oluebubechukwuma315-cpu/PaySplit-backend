from functools import lru_cache

from app.core.config import settings
from app.integrations.payments.base import PaymentProvider
from app.integrations.payments.fake import FakePaymentProvider


@lru_cache
def get_payment_provider() -> PaymentProvider:
    if settings.payment_provider == "fake":
        return FakePaymentProvider()

    if settings.payment_provider == "paystack":
        from app.integrations.payments.paystack import PaystackProvider

        return PaystackProvider()

    raise ValueError(
        f"Unsupported payment provider: {settings.payment_provider}"
    )
