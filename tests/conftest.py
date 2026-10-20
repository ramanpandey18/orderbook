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

from app.db.session import Base, engine
from app.api.deps import get_db
from app.main import app
from app.services.runtime import matching_engine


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
            from app.domain.models import Market, User, UserAccount

            db.add_all([
                User(id=1, name="Harrie"),
                User(id=2, name="Bonnie"),
            ])
            db.add(
                Market(
                    id=1,
                    symbol="BTC-INR",
                    base_asset="BTC",
                    quote_asset="INR",
                )
            )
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
            db.commit()

        def override_get_db():
            db = TestSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        matching_engine.reset()

        with TestClient(app) as test_client:
            yield test_client

    finally:
        app.dependency_overrides.clear()
        matching_engine.reset()
