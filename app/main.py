from contextlib import asynccontextmanager
from fastapi import FastAPI
from sqlalchemy import select
from fastapi import Header

from app.api.routes import router
from app.db.session import Base, SessionLocal, engine
from app.domain.models import Market, User, UserAccount
from app.services.runtime import order_service


def initialize_database() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        # Seed data is inserted only into an empty database.
        if db.scalar(select(User.id).limit(1)) is None:
            db.add_all([
    User(id=1, name="Harrie"),
    User(id=2, name="Bonnie"),
])
            db.flush()
            db.add_all([
                Market(id=1, symbol="BTC-INR", base_asset="BTC", quote_asset="INR"),
                UserAccount(user_id=1, asset="INR", balance=10000000, locked=0),
                UserAccount(user_id=1, asset="BTC", balance=10, locked=0),
                UserAccount(user_id=2, asset="INR", balance=10000000, locked=0),
                UserAccount(user_id=2, asset="BTC", balance=10, locked=0),
            ])
            db.commit()
        order_service.rebuild(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="Mini Exchange",
    description="Educational limit-order exchange. Not for real funds or production trading.",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(router)


@app.get("/")
def root():
    return {"name": "Mini Exchange", "docs": "/docs", "warning": "Educational project only"}
