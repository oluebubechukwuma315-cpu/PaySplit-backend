from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import sessionmaker

import scripts.create_admin as admin_script
from app.core.security import hash_password
from app.models.user import User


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
        email_verified_at=datetime.now(UTC),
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


def test_create_admin_refuses_unverified_account(
    db, monkeypatch, capsys
):
    email = f"unverified_{uuid4().hex[:10]}@example.com"

    user = User(
        first_name="Test",
        last_name="User",
        email=email,
        password_hash=hash_password("AdminTest123"),
        role="user",
        is_active=False,
        email_verified_at=None,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    test_session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        expire_on_commit=False,
    )

    monkeypatch.setattr(
        admin_script,
        "SessionLocal",
        test_session_factory,
    )

    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": email,
    )

    admin_script.create_admin()

    db.refresh(user)

    assert user.role == "user"
    assert user.is_active is False
    assert user.email_verified_at is None

    output = capsys.readouterr().out
    assert "not verified" in output.lower()