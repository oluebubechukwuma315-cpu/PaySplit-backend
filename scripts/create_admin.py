
from datetime import datetime, timezone
from getpass import getpass

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.user import User
from app.core.security import hash_password


def create_admin():
    email = input("Admin email: ").strip().lower()
    first_name = input("First name: ").strip()
    last_name = input("Last name: ").strip()
    password = getpass("Admin password: ")

    if len(password) < 8 or not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        print("Password must be at least 8 characters and contain a letter and number.")
        return

    db = SessionLocal()

    try:
        user = db.scalar(
            select(User).where(User.email == email)
        )

        if user:
            user.role = "admin"
            user.is_active = True
            user.email_verified_at = (
                user.email_verified_at or datetime.now(timezone.utc)
            )
            print("Existing user promoted to admin.")

        else:
            user = User(
                first_name=first_name,
                last_name=last_name,
                email=email,
                password_hash=hash_password(password),
                role="admin",
                is_active=True,
                email_verified_at=datetime.now(timezone.utc),
            )
            db.add(user)
            print("Admin account created.")

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


if __name__ == "__main__":
    create_admin()
