from uuid import UUID

from limits import parse
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.core.config import settings

limiter = Limiter(
    key_func=get_remote_address,
    enabled=settings.rate_limit_enabled,
)

ACCOUNT_LOOKUPS = parse("30/hour")


def allow_account_lookup(user_id: UUID) -> bool:
    """Count one bank account lookup. Per user, whatever their IP."""
    if not limiter.enabled:
        return True

    return limiter.limiter.hit(
        ACCOUNT_LOOKUPS,
        "account-lookup",
        str(user_id),
    )
