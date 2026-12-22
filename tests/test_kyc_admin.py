import hashlib
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from app.core.security import hash_password
from app.models.audit_event import AuditEvent
from app.models.kyc_verification import KycVerification
from app.models.user import User


def create_user(db, role="user"):
    password = "AdminTest123"

    user = User(
        first_name="Test",
        last_name="User",
        email=f"kyc_admin_{uuid4().hex[:12]}@example.com",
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
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )

    assert response.status_code == 200

    return {
        "Authorization": f"Bearer {response.json()['access_token']}"
    }


def create_pending_review(db, user):
    identity_hash = hashlib.sha256(
        uuid4().hex.encode()
    ).hexdigest()

    verification = KycVerification(
        user_id=user.id,
        status="pending_review",
        attempts=0,
        id_type="BVN",
        id_number_hash=identity_hash,
        id_last4="1234",
        legal_first_name="Different",
        legal_last_name="Name",
        name_matches=False,
    )

    db.add(verification)
    db.commit()
    db.refresh(verification)

    return verification


def get_audit_actions(db, user_id):
    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.user_id == user_id
        )
    ).all()

    return [event.action for event in events]


def test_customer_cannot_review_kyc(client, db):
    customer, password = create_user(db,"user")
    target, _ = create_user(db,"user")

    create_pending_review(db, target)

    headers = login(client, customer.email, password)

    response = client.post(
        f"/api/v1/admin/kyc/{target.id}/review",
        json={"decision": "approve"},
        headers=headers,
    )

    assert response.status_code == 403


def test_admin_can_approve_kyc_review(client, db):
    admin, password = create_user(db, "admin")
    customer, _ = create_user(db, "user")

    verification = create_pending_review(db, customer)
    headers = login(client, admin.email, password)

    response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "approve"},
        headers=headers,
    )

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.status == "approved"
    assert verification.approved_at is not None


def test_admin_can_reject_kyc_review(client, db):
    admin, password = create_user(db, "admin")
    customer, _ = create_user(db, "user")

    verification = create_pending_review(db, customer)
    headers = login(client, admin.email, password)

    response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "reject"},
        headers=headers,
    )

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.status == "rejected"
    assert verification.failure_reason == "rejected_by_review"


def test_admin_cannot_review_decided_kyc_again(client, db):
    admin, password = create_user(db, "admin")
    customer, _ = create_user(db, "user")

    verification = create_pending_review(db, customer)
    headers = login(client, admin.email, password)

    first_response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "approve"},
        headers=headers,
    )

    assert first_response.status_code == 200

    second_response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "reject"},
        headers=headers,
    )

    assert second_response.status_code == 404

    db.refresh(verification)

    assert verification.status == "approved"


def test_admin_approval_records_audit_and_sends_email(
    client, db, monkeypatch
):
    admin, password = create_user(db, "admin")
    customer, _ = create_user(db, "user")

    create_pending_review(db, customer)

    sent_emails = []

    def fake_send_email(to, subject, html_body, text_body):
        sent_emails.append({
            "to": to,
            "subject": subject,
            "html": html_body,
            "text": text_body,
        })

    monkeypatch.setattr(
        "app.api.routes.admin.safe_send_email",
        fake_send_email,
    )

    headers = login(client, admin.email, password)

    response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "approve"},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "approved"

    # Audit events
    customer_actions = get_audit_actions(db, customer.id)
    admin_actions = get_audit_actions(db, admin.id)

    assert "kyc_approved" in customer_actions
    assert "admin_kyc_review" in admin_actions

    # Email
    assert len(sent_emails) == 1

    assert sent_emails[0]["to"] == customer.email
    assert sent_emails[0]["subject"] == "Your identity is verified"


def test_admin_rejection_records_audit_and_sends_email(
    client, db, monkeypatch
):
    admin, password = create_user(db, "admin")
    customer, _ = create_user(db, "user")

    create_pending_review(db, customer)

    sent_emails = []

    def fake_send_email(to, subject, html_body, text_body):
        sent_emails.append({
            "to": to,
            "subject": subject,
            "html": html_body,
            "text": text_body,
        })

    monkeypatch.setattr(
        "app.api.routes.admin.safe_send_email",
        fake_send_email,
    )

    headers = login(client, admin.email, password)

    response = client.post(
        f"/api/v1/admin/kyc/{customer.id}/review",
        json={"decision": "reject"},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"

    # Audit events
    customer_actions = get_audit_actions(db, customer.id)
    admin_actions = get_audit_actions(db, admin.id)

    assert "kyc_rejected" in customer_actions
    assert "admin_kyc_review" in admin_actions

    # Email
    assert len(sent_emails) == 1

    assert sent_emails[0]["to"] == customer.email
    assert sent_emails[0]["subject"] == "We couldn't verify your identity"