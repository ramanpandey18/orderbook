import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth_routes import router as auth_router
from app.api.deposit_routes import router as deposit_router
from app.api.middleware import ObservabilityMiddleware
from app.api.routes import router
from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.domain.models import Market
from app.services.leader import SingleWriterLease
from app.services.runtime import order_service

logger = logging.getLogger(__name__)


def _seed_market(db: Session) -> None:
    """Ensure the demo market exists. Users and balances are not seeded."""
    if db.scalar(select(Market.id).where(Market.symbol == "BTC-INR")) is not None:
        return
    db.add(
        Market(
            symbol="BTC-INR",
            base_asset="BTC",
            quote_asset="INR",
            active=True,
        )
    )
    db.commit()


def initialize_database() -> None:
    # PostgreSQL schema is owned by Alembic; run `alembic upgrade head` first.
    with SessionLocal() as db:
        _seed_market(db)
        order_service.rebuild(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    if (
        settings.jwt_secret == "change-me-in-production-use-32-bytes"
        and settings.app_env not in ("local", "test")
    ):
        logger.warning("JWT_SECRET is using the insecure default value")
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
    version="0.3.0",
    lifespan=lifespan,
)
app.add_middleware(ObservabilityMiddleware)
app.include_router(auth_router)
app.include_router(deposit_router)
app.include_router(router)


@app.get("/")
def root():
    return {"name": "Mini Exchange", "docs": "/docs", "warning": "Educational project only"}
