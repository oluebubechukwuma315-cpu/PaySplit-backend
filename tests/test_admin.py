
from datetime import datetime, timezone
from uuid import uuid4

from app.models.user import User
from app.core.security import hash_password


def create_test_user(db, role):
    password = "AdminTest123"
    email = f"{role}_{uuid4().hex[:10]}@example.com"

    user = User(
        first_name="Test",
        last_name="User",
        email=email,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
        email_verified_at=datetime.now(timezone.utc),
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user, password


def login(client, email, password):
    return client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password,
        },
    )


def test_admin_dashboard_requires_authentication(client):
    response = client.get("/api/v1/admin/dashboard")

    assert response.status_code == 401


def test_normal_user_cannot_access_admin_dashboard(client, db):
    user, password = create_test_user(db, "user")

    tokens = login(client, user.email, password)
    assert tokens.status_code == 200

    response = client.get(
        "/api/v1/admin/dashboard",
        headers={
            "Authorization": (
                f"Bearer {tokens.json()['access_token']}"
            )
        },
    )

    assert response.status_code == 403


def test_admin_can_access_dashboard(client, db):
    admin, password = create_test_user(db, "admin")

    tokens = login(client, admin.email, password)
    assert tokens.status_code == 200

    response = client.get(
        "/api/v1/admin/dashboard",
        headers={
            "Authorization": (
                f"Bearer {tokens.json()['access_token']}"
            )
        },
    )

    assert response.status_code == 200
    assert response.json()["admin_id"] == str(admin.id)
