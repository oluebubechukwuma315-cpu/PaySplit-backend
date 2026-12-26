from app.core.errors import AppError


def check_idempotency_key(key: str | None) -> str:
    key = (key or "").strip()

    if not 0 < len(key) <= 64:
        raise AppError(
            422,
            "idempotency_key_required",
            "Send an Idempotency-Key header of 1 to 64 characters.",
        )

    return key


def key_reused() -> AppError:
    """A key can only ever mean one request."""
    return AppError(
        409,
        "idempotency_key_reused",
        "This Idempotency-Key was already used for something else.",
    )
