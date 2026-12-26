
from collections.abc import Sequence
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.session import Base, get_db
from app.main import app
from app.models.queued_email import QueuedEmail
from app.services import email_queue

TEST_DATABASE_URL = settings.test_database_url

if not TEST_DATABASE_URL or "paysplit_test" not in TEST_DATABASE_URL:
    raise RuntimeError(
        "TEST_DATABASE_URL must point to paysplit_test."
    )

engine = create_engine(TEST_DATABASE_URL)

TestingSessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
)

# Give each ordinary test a separate IP address.
_ip_counter = count(1)


def get_test_ip():
    number = next(_ip_counter)
    return f"198.18.{number // 254}.{number % 254 + 1}"


def override_get_db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


class Outbox(Sequence):
    """Every email since it was made, in order. Nothing is really sent.

    Looking at it does the mailer's work first, so only emails that were
    queued and committed show up.
    """

    def __init__(self, monkeypatch):
        self.sent = []
        monkeypatch.setattr(
            email_queue, "send_email", lambda **email: self.sent.append(email)
        )
        with TestingSessionLocal() as session:
            session.execute(delete(QueuedEmail))
            session.commit()

    def look(self):
        email_queue.send_waiting_emails(TestingSessionLocal)
        return self.sent

    def __getitem__(self, index):
        return self.look()[index]

    def __len__(self):
        return len(self.look())


@pytest.fixture(autouse=True)
def outbox(monkeypatch):
    return Outbox(monkeypatch)


@pytest.fixture
def client():
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(
        app,
        client=(get_test_ip(), 50000),
    ) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture
def client_for_ip():
    def create_client(ip):
        app.dependency_overrides[get_db] = override_get_db
        return TestClient(
            app,
            client=(ip, 50000),
        )

    yield create_client
    app.dependency_overrides.clear()
