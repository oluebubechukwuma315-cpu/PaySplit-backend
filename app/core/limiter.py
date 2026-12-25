from uuid import UUID

from limits import RateLimitItem, parse
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.core.config import settings

limiter = Limiter(
    key_func=get_remote_address,
    enabled=settings.rate_limit_enabled,
)

ACCOUNT_LOOKUPS = parse("30/hour")
STATEMENTS = parse("20/hour")


def allow(limit: RateLimitItem, name: str, user_id: UUID) -> bool:
    """Count one use. Per user, whatever their IP."""
    if not limiter.enabled:
        return True

    return limiter.limiter.hit(limit, name, str(user_id))


def allow_account_lookup(user_id: UUID) -> bool:
    return allow(ACCOUNT_LOOKUPS, "account-lookup", user_id)


def allow_statement(user_id: UUID) -> bool:
    return allow(STATEMENTS, "statement", user_id)
