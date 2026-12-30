from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings

# hide_parameters keeps names and amounts out of logged database errors.
engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    hide_parameters=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Every table model inherits from this, so Alembic can find it."""


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
