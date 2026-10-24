import os
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

# Load the test database URL from the environment or .env file.
env_file = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
test_database_url = (
    os.environ.get("TEST_DATABASE_URL")
    or env_file.get("TEST_DATABASE_URL")
)

if not test_database_url:
    raise RuntimeError(
        "TEST_DATABASE_URL is required. Configure it to point to "
        "your separate PostgreSQL test database, exchange_test."
    )

if not test_database_url.startswith("postgresql+psycopg://"):
    raise RuntimeError("Tests must use PostgreSQL with the psycopg driver.")

if test_database_url.rstrip("/").endswith("/exchange"):
    raise RuntimeError(
        "Refusing to run tests against the production/demo exchange database."
    )

# Set this before importing app modules, because they create the engine
# when app.db.session is imported.
os.environ["DATABASE_URL"] = test_database_url
# Tests drive order placement directly and do not need the cross-process lease.
os.environ["ENFORCE_SINGLE_WRITER"] = "false"
# Keep legacy header-based tests working while JWT flows are covered separately.
os.environ["ALLOW_DEMO_IDENTITY"] = "true"
os.environ["RATE_LIMIT_BACKEND"] = "memory"
os.environ["ORDER_RATE_PER_SECOND"] = "1"
os.environ["ORDER_RATE_BURST"] = "5"
os.environ["READ_RATE_PER_SECOND"] = "1000"
os.environ["READ_RATE_BURST"] = "1000"
os.environ["AUTH_RATE_PER_MINUTE"] = "600"
os.environ["AUTH_RATE_BURST"] = "100"

from app.api.deps import get_db
from app.db.session import Base, engine
from app.main import app
from app.services.auth_service import hash_password, sync_user_id_sequence
from app.services.rate_limit import reset_rate_limits
from app.services.runtime import matching_engine

DEMO_EMAILS = {1: "harrie@example.com", 2: "bonnie@example.com"}
DEMO_PASSWORD = "demo-password"

TestSession = sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
)


@pytest.fixture()
def client():
    # This destructive cleanup is restricted to the dedicated test database.
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    try:
        with TestSession() as db:
            from app.domain.models import LedgerEntry, Market, User, UserAccount

            password_hash = hash_password(DEMO_PASSWORD)
            db.add_all([
                User(
                    id=1,
                    name="Harrie",
                    email=DEMO_EMAILS[1],
                    password_hash=password_hash,
                    is_active=True,
                    role="USER",
                    token_version=1,
                ),
                User(
                    id=2,
                    name="Bonnie",
                    email=DEMO_EMAILS[2],
                    password_hash=password_hash,
                    is_active=True,
                    role="USER",
                    token_version=1,
                ),
            ])
            db.add(
                Market(
                    id=1,
                    symbol="BTC-INR",
                    base_asset="BTC",
                    quote_asset="INR",
                    active=True,
                )
            )
            db.flush()
            db.add_all([
                UserAccount(
                    user_id=1, asset="INR",
                    balance=10000000, locked=0,
                ),
                UserAccount(
                    user_id=1, asset="BTC",
                    balance=10, locked=0,
                ),
                UserAccount(
                    user_id=2, asset="INR",
                    balance=10000000, locked=0,
                ),
                UserAccount(
                    user_id=2, asset="BTC",
                    balance=10, locked=0,
                ),
            ])
            db.flush()
            db.add_all([
                LedgerEntry(
                    user_id=user_id, asset=asset, dimension="BALANCE",
                    entry_type="DEPOSIT", amount=amount,
                    reference="seed", note="Opening balance",
                )
                for user_id, asset, amount in (
                    (1, "INR", 10000000),
                    (1, "BTC", 10),
                    (2, "INR", 10000000),
                    (2, "BTC", 10),
                )
            ])
            db.commit()
            sync_user_id_sequence(db)

        def override_get_db():
            db = TestSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        matching_engine.reset()
        reset_rate_limits()

        with TestClient(app) as test_client:
            yield test_client

    finally:
        app.dependency_overrides.clear()
        matching_engine.reset()
        reset_rate_limits()


@pytest.fixture()
def auth_headers(client):
    def _headers(user_id: int = 1) -> dict[str, str]:
        response = client.post(
            "/auth/token",
            json={"email": DEMO_EMAILS[user_id], "password": DEMO_PASSWORD},
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _headers


@pytest.fixture()
def db(client):
    """A session against the same seeded test database used by the API fixture."""
    session = TestSession()
    try:
        yield session
    finally:
        session.close()
