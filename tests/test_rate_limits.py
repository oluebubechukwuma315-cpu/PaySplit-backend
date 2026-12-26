
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.limiter import limiter


def test_registration_rate_limit(client_for_ip):
    if not settings.rate_limit_enabled:
        pytest.skip("Rate limiting is disabled.")

    limiter.reset()

    with client_for_ip("198.51.100.91") as client:
        responses = []

        for _ in range(6):
            response = client.post(
                "/api/v1/auth/register",
                json={
                    "first_name": "Test",
                    "last_name": "User",
                    "email": f"{uuid4().hex}@example.com",
                    "password": "ValidPass123",
                    "confirm_password": "ValidPass123",
                },
            )

            responses.append(response.status_code)

    assert responses[:5] == [201] * 5
    assert responses[5] == 429
