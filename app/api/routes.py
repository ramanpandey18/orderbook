from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.domain.models import LedgerEntry, Market, Order, Trade, UserAccount
from app.domain.schemas import (
    AccountResponse,
    MarketDepthResponse,
    OrderResponse,
    PlaceOrderRequest,
    TradeResponse,
)
from app.services.integrations import cache_get, cache_set, rabbitmq_ping, redis_ping
from app.services.order_service import ExchangeError
from app.services.runtime import matching_engine, order_service

router = APIRouter()


def current_user(x_user_id: int = Header(default=1, alias="X-User-ID")) -> int:
    # Deliberately simulated identity for this educational MVP, not real authentication.
    if x_user_id <= 0:
        raise HTTPException(401, "X-User-ID must be a positive integer")
    return x_user_id


def handle_exchange_error(fn):
    try:
        return fn()
    except ExchangeError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@router.get("/health/live")
def health_live():
    # Liveness: the process is up. No dependencies are checked.
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    # Readiness: the process can serve traffic (database reachable).
    db.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "services": {
            "database": "ok",
            "redis": "ok" if redis_ping() else "unavailable",
            "rabbitmq": "ok" if rabbitmq_ping() else "unavailable",
        },
    }


@router.get("/health")
def health(db: Session = Depends(get_db)):
    database = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        database = "unavailable"
    return {
        "status": "ok" if database == "ok" else "degraded",
        "services": {
            "api": "ok",
            "database": database,
            "redis": "ok" if redis_ping() else "unavailable",
            "rabbitmq": "ok" if rabbitmq_ping() else "unavailable",
        },
    }


@router.get("/markets")
def list_markets(db: Session = Depends(get_db)):
    return db.scalars(select(Market).order_by(Market.id)).all()



@router.post(
    "/markets/{market_id}/orders",
    response_model=OrderResponse,
    status_code=201,
)
def place_order(
    market_id: int,
    body: PlaceOrderRequest,
    user_id: int = Depends(current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        max_length=100,
    ),
):
    return handle_exchange_error(
        lambda: order_service.place(
            db,
            user_id,
            market_id,
            body.side,
            body.qty,
            body.price,
            idempotency_key=idempotency_key,
        )
    )

@router.delete("/orders/{order_id}", response_model=OrderResponse)
def cancel_order(order_id: int, user_id: int = Depends(current_user),
                 db: Session = Depends(get_db)):
    return handle_exchange_error(lambda: order_service.cancel(db, user_id, order_id))


@router.get("/orders", response_model=list[OrderResponse])
def list_orders(user_id: int = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Order).where(Order.user_id == user_id)
                      .order_by(Order.id.desc()).limit(100)).all()


@router.get("/markets/{market_id}/trades", response_model=list[TradeResponse])
def market_trades(market_id: int, limit: int = Query(default=50, ge=1, le=500),
                  db: Session = Depends(get_db)):
    key = f"market:{market_id}:trades"
    cached = cache_get(key) if limit == 50 else None
    if cached is not None:
        return cached
    rows = db.scalars(select(Trade).where(Trade.market_id == market_id)
                      .order_by(Trade.id.desc()).limit(limit)).all()
    result = [{"id": row.id, "market_id": row.market_id, "buy_order_id": row.buy_order_id,
               "sell_order_id": row.sell_order_id, "buyer_user_id": row.buyer_user_id,
               "seller_user_id": row.seller_user_id, "quantity": str(row.quantity),
               "price": str(row.price), "created_at": row.created_at.isoformat()} for row in rows]
    if limit == 50:
        cache_set(key, result, ttl=3)
    return result


@router.get("/markets/{market_id}/depth", response_model=MarketDepthResponse)
def market_depth(market_id: int, limit: int = Query(default=20, ge=1, le=100),
                 db: Session = Depends(get_db)):
    market = db.get(Market, market_id)
    if market is None:
        raise HTTPException(404, "Market not found")
    key = f"market:{market_id}:depth"
    cached = cache_get(key) if limit == 20 else None
    if cached is not None:
        return cached
    snapshot = matching_engine.depth(market.symbol, limit)
    result = {"market": market.symbol, **snapshot}
    if limit == 20:
        cache_set(key, result, ttl=3)
    return result


@router.get("/accounts", response_model=list[AccountResponse])
def accounts(user_id: int = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(UserAccount).where(UserAccount.user_id == user_id)
                      .order_by(UserAccount.asset)).all()
    return [{"user_id": a.user_id, "asset": a.asset, "balance": a.balance,
             "locked": a.locked, "available": a.available} for a in rows]


@router.get("/ledger")
def ledger(user_id: int = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user_id)
                      .order_by(LedgerEntry.id.desc()).limit(100)).all()
    return [{"id": r.id, "asset": r.asset, "dimension": r.dimension,
             "entry_type": r.entry_type, "amount": r.amount,
             "reference": r.reference, "note": r.note,
             "created_at": r.created_at} for r in rows]
