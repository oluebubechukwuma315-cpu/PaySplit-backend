"""Paystack signs every webhook. Both of its schemes are checked here."""

import hashlib
import hmac
import time


def _hex(key: str, message: bytes) -> str:
    return hmac.new(key.encode(), message, hashlib.sha512).hexdigest()


def new_signature_is_valid(
    secret: str, raw_body: bytes, header: str, tolerance: int = 300,
) -> bool:
    """Paystack-Signature: t=<unix seconds>,v1=<key id>:<hex>"""
    sent_at = None
    candidates = []

    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            if sent_at is not None or not (value.isascii() and value.isdigit()):
                return False
            sent_at = value
        elif key == "v1":
            candidates.append(value.partition(":")[2])

    if sent_at is None or abs(time.time() - int(sent_at)) > tolerance:
        return False

    expected = _hex(secret, sent_at.encode() + b"." + raw_body)
    return any(
        hmac.compare_digest(expected.encode(), c.encode()) for c in candidates
    )


def old_signature_is_valid(
    secret_key: str, raw_body: bytes, header: str,
) -> bool:
    """x-paystack-signature: <hex>, signed with the API secret key"""
    expected = _hex(secret_key, raw_body)
    return hmac.compare_digest(expected.encode(), header.encode())
