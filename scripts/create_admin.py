

from getpass import getpass

from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.user import User


def create_admin():
    email = input("Admin email: ").strip().lower()

    db = SessionLocal()

    try:
        user = db.scalar(
            select(User).where(User.email == email)
        )

        if user:
            if user.email_verified_at is None:
                print(
                    "Cannot promote this account: "
                    "the email address is not verified."
                )
                return
            confirm = input("This email is verified. Promote this account to admin? (y/N): ").strip().lower()
            if confirm != "y":
                print("Admin upgrade cancelled!!!")
                return
            user.role = "admin"
            user.is_active = True

            db.commit()

            print("Existing verified account promoted to admin.")
            print("Its existing password has been retained.")
            return

        first_name = input("First name: ").strip()
        last_name = input("Last name: ").strip()
        password = getpass("Admin password: ")
        if not first_name or not last_name:
            print("First and Last Name are required")
            return
        if (
            len(password) < 8
            or not any(c.isalpha() for c in password)
            or not any(c.isdigit() for c in password)
        ):
            print(
                "Password must be at least 8 characters "
                "and contain a letter and number."
            )
            return

        user = User(
            first_name=first_name,
            last_name=last_name,
            email=email,
            password_hash=hash_password(password),
            role="admin",
            # Signing in still needs a verified email.
            is_active=True,
        )

        db.add(user)
        db.commit()

        print("Admin account created.")
        print("Complete email verification before signing in.")
    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


if __name__ == "__main__":
    create_admin()