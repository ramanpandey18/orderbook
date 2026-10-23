from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import router
from app.core.config import settings
from app.db.session import SessionLocal
from app.domain.models import LedgerEntry, Market, User, UserAccount
from app.services.leader import SingleWriterLease
from app.services.runtime import order_service


def _seed(db: Session) -> None:
    """Seed demo users, one market, and opening balances (idempotent)."""
    if db.scalar(select(User.id).limit(1)) is not None:
        return

    db.add_all([User(id=1, name="Harrie"), User(id=2, name="Bonnie")])
    db.flush()
    db.add_all(
        [
            Market(
                id=1,
                symbol="BTC-INR",
                base_asset="BTC",
                quote_asset="INR",
                active=True,
            ),
            UserAccount(user_id=1, asset="INR", balance=Decimal(10000000), locked=Decimal(0)),
            UserAccount(user_id=1, asset="BTC", balance=Decimal(10), locked=Decimal(0)),
            UserAccount(user_id=2, asset="INR", balance=Decimal(10000000), locked=Decimal(0)),
            UserAccount(user_id=2, asset="BTC", balance=Decimal(10), locked=Decimal(0)),
        ]
    )
    db.flush()
    # Opening balances are ledger entries so balances can be reconciled.
    db.add_all(
        [
            LedgerEntry(
                user_id=user_id,
                asset=asset,
                dimension="BALANCE",
                entry_type="DEPOSIT",
                amount=amount,
                reference="seed",
                note="Opening balance",
            )
            for user_id, asset, amount in (
                (1, "INR", Decimal(10000000)),
                (1, "BTC", Decimal(10)),
                (2, "INR", Decimal(10000000)),
                (2, "BTC", Decimal(10)),
            )
        ]
    )
    db.commit()


def initialize_database() -> None:
    # PostgreSQL schema is owned by Alembic; run `alembic upgrade head` first.
    with SessionLocal() as db:
        _seed(db)
        order_service.rebuild(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    lease = SingleWriterLease()
    if settings.enforce_single_writer and not lease.acquire():
        raise RuntimeError(
            "Another matcher instance holds the single-writer lease for this database"
        )
    try:
        initialize_database()
        yield
    finally:
        lease.release()


app = FastAPI(
    title="Mini Exchange",
    description="Educational limit-order exchange. Not for real funds or production trading.",
    version="0.2.0",
    lifespan=lifespan,
)
app.include_router(router)


@app.get("/")
def root():
    return {"name": "Mini Exchange", "docs": "/docs", "warning": "Educational project only"}
