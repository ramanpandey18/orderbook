import hashlib
import logging
from decimal import Decimal
from threading import RLock

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import metrics
from app.domain.models import LedgerEntry, Market, Order, Trade, UserAccount
from app.services import outbox
from app.services.integrations import invalidate_market_cache
from app.services.matching_engine import BookOrder, MatchingEngine

logger = logging.getLogger(__name__)

# Serializes order placement/cancel operations within this one process.
# Cross-process safety comes from the single-writer lease (see services/leader.py).
exchange_lock = RLock()


class ExchangeError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class OrderService:
    def __init__(self, engine: MatchingEngine):
        self.engine = engine

    @staticmethod
    def _canonical(value: Decimal) -> str:
        return format(Decimal(value).quantize(Decimal("0.00000001")), "f")

    @classmethod
    def request_hash(cls, market_id: int, side: str, qty: Decimal, price: Decimal) -> str:
        payload = "|".join(
            (str(market_id), side, cls._canonical(qty), cls._canonical(price))
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _account(
        db: Session, user_id: int, asset: str, for_update: bool = False
    ) -> UserAccount:
        stmt = select(UserAccount).where(
            UserAccount.user_id == user_id, UserAccount.asset == asset
        )
        if for_update:
            stmt = stmt.with_for_update()
        account = db.scalar(stmt)
        if account is None:
            raise ExchangeError(f"No {asset} account for user {user_id}", 404)
        return account

    @staticmethod
    def _ledger(
        db: Session,
        user_id: int,
        asset: str,
        dimension: str,
        entry_type: str,
        amount: Decimal,
        reference: str,
        note: str = "",
    ) -> None:
        db.add(
            LedgerEntry(
                user_id=user_id,
                asset=asset,
                dimension=dimension,
                entry_type=entry_type,
                amount=Decimal(amount),
                reference=str(reference),
                note=note,
            )
        )

    @classmethod
    def _replay(
        cls,
        existing: Order,
        market_id: int,
        side: str,
        qty: Decimal,
        price: Decimal,
        request_hash: str,
    ) -> Order:
        if existing.request_hash is not None:
            same_request = existing.request_hash == request_hash
        else:
            # Orders created before the request_hash column existed.
            same_request = (
                existing.market_id == market_id
                and existing.side == side
                and existing.quantity == qty
                and existing.price == price
            )
        if not same_request:
            raise ExchangeError(
                "Idempotency key already used for a different order", 409
            )
        return existing

    def place(
        self,
        db: Session,
        user_id: int,
        market_id: int,
        side: str,
        qty: Decimal,
        price: Decimal,
        idempotency_key: str | None = None,
    ) -> Order:
        with exchange_lock:
            qty, price = Decimal(qty), Decimal(price)
            request_hash = self.request_hash(market_id, side, qty, price)
            logger.debug(
                "order_place_started",
                extra={
                    "user_id": user_id,
                    "market_id": market_id,
                    "side": side,
                    "qty": str(qty),
                    "price": str(price),
                },
            )

            if idempotency_key is not None:
                existing = db.scalar(
                    select(Order).where(
                        Order.user_id == user_id,
                        Order.idempotency_key == idempotency_key,
                    )
                )
                if existing is not None:
                    logger.info(
                        "order_idempotent_replay",
                        extra={"user_id": user_id, "order_id": existing.id},
                    )
                    return self._replay(
                        existing, market_id, side, qty, price, request_hash
                    )

            market = db.get(Market, market_id)
            if market is None or not market.active:
                raise ExchangeError("Market not found or inactive", 404)

            if qty <= 0 or price <= 0:
                raise ExchangeError("qty and price must be greater than zero")

            # Reserve quote currency for bids; reserve base currency for asks.
            asset = market.quote_asset if side == "BUY" else market.base_asset
            reserve = qty * price if side == "BUY" else qty

            order: Order | None = None
            book_touched = False
            try:
                account = self._account(db, user_id, asset, for_update=True)
                if account.available < reserve:
                    raise ExchangeError(f"Insufficient available {asset} balance")

                order = Order(
                    user_id=user_id,
                    market_id=market_id,
                    side=side,
                    quantity=qty,
                    remaining_qty=qty,
                    price=price,
                    status="OPEN",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                db.add(order)
                account.locked = Decimal(account.locked) + reserve
                account.version += 1
                db.flush()
                self._ledger(
                    db,
                    user_id,
                    asset,
                    "LOCKED",
                    "RESERVE",
                    reserve,
                    f"order:{order.id}",
                    "Funds reserved for order",
                )

                incoming = BookOrder(order.id, user_id, side, price, qty, 0)
                book_touched = True
                matches = self.engine.submit(market.symbol, incoming)

                # All settlement is applied in the same transaction as the reservation.
                event_trades = []
                resting_updates: dict[int, dict] = {}
                for match in matches:
                    buy_order = db.get(Order, match.buy.order_id)
                    sell_order = db.get(Order, match.sell.order_id)
                    if buy_order is None or sell_order is None:
                        raise ExchangeError("Matched order missing from database", 500)
                    buy_order.remaining_qty = match.buy_remaining_after
                    sell_order.remaining_qty = match.sell_remaining_after
                    buy_order.status = (
                        "FILLED" if match.buy_remaining_after == 0 else "PARTIAL"
                    )
                    sell_order.status = (
                        "FILLED" if match.sell_remaining_after == 0 else "PARTIAL"
                    )
                    trade = Trade(
                        market_id=market_id,
                        buy_order_id=buy_order.id,
                        sell_order_id=sell_order.id,
                        buyer_user_id=buy_order.user_id,
                        seller_user_id=sell_order.user_id,
                        quantity=match.qty,
                        price=match.price,
                    )
                    db.add(trade)
                    db.flush()
                    for resting in (buy_order, sell_order):
                        if resting.id != order.id:
                            resting_updates[resting.id] = {
                                "order": resting,
                                "trade_id": trade.id,
                            }

                    # Lock the four affected rows in a deterministic order so that
                    # concurrent settlements cannot deadlock each other.
                    keys = sorted(
                        {
                            (buy_order.user_id, market.quote_asset),
                            (buy_order.user_id, market.base_asset),
                            (sell_order.user_id, market.base_asset),
                            (sell_order.user_id, market.quote_asset),
                        }
                    )
                    accounts = {
                        key: self._account(db, key[0], key[1], for_update=True)
                        for key in keys
                    }
                    buyer_quote = accounts[(buy_order.user_id, market.quote_asset)]
                    buyer_base = accounts[(buy_order.user_id, market.base_asset)]
                    seller_base = accounts[(sell_order.user_id, market.base_asset)]
                    seller_quote = accounts[(sell_order.user_id, market.quote_asset)]

                    cost_at_limit = match.qty * Decimal(buy_order.price)
                    actual_cost = match.qty * match.price
                    buyer_quote.locked = Decimal(buyer_quote.locked) - cost_at_limit
                    buyer_quote.balance = Decimal(buyer_quote.balance) - actual_cost
                    buyer_base.balance = Decimal(buyer_base.balance) + match.qty
                    seller_base.locked = Decimal(seller_base.locked) - match.qty
                    seller_base.balance = Decimal(seller_base.balance) - match.qty
                    seller_quote.balance = Decimal(seller_quote.balance) + actual_cost

                    # Buyer locked the limit-price amount. Releasing that full reserve
                    # and debiting only the actual cost returns price improvement.
                    self._ledger(
                        db, buy_order.user_id, market.quote_asset, "LOCKED",
                        "LOCK_RELEASE", -cost_at_limit, f"trade:{trade.id}",
                        "Release buy reserve at limit price",
                    )
                    self._ledger(
                        db, buy_order.user_id, market.quote_asset, "BALANCE",
                        "TRADE_DEBIT", -actual_cost, f"trade:{trade.id}",
                    )
                    self._ledger(
                        db, buy_order.user_id, market.base_asset, "BALANCE",
                        "TRADE_CREDIT", match.qty, f"trade:{trade.id}",
                    )
                    self._ledger(
                        db, sell_order.user_id, market.base_asset, "LOCKED",
                        "LOCK_RELEASE", -match.qty, f"trade:{trade.id}",
                        "Release sell reserve",
                    )
                    self._ledger(
                        db, sell_order.user_id, market.base_asset, "BALANCE",
                        "TRADE_DEBIT", -match.qty, f"trade:{trade.id}",
                    )
                    self._ledger(
                        db, sell_order.user_id, market.quote_asset, "BALANCE",
                        "TRADE_CREDIT", actual_cost, f"trade:{trade.id}",
                    )

                    buyer_quote.version += 1
                    buyer_base.version += 1
                    seller_base.version += 1
                    seller_quote.version += 1
                    event_trades.append(
                        {
                            "trade_id": trade.id,
                            "market_id": market_id,
                            "buy_order_id": buy_order.id,
                            "sell_order_id": sell_order.id,
                            "quantity": str(match.qty),
                            "price": str(match.price),
                        }
                    )

                # Incoming order remainder may be resting in the book.
                order.remaining_qty = incoming.remaining_qty
                order.status = (
                    "FILLED"
                    if incoming.remaining_qty == 0
                    else "PARTIAL" if matches else "OPEN"
                )

                outbox.enqueue(
                    db,
                    "OrderPlaced",
                    "order",
                    str(order.id),
                    {
                        "order_id": order.id,
                        "user_id": user_id,
                        "market_id": market_id,
                        "side": side,
                        "status": order.status,
                        "remaining_qty": str(order.remaining_qty),
                    },
                )
                for trade_event in event_trades:
                    outbox.enqueue(
                        db,
                        "TradeExecuted",
                        "trade",
                        str(trade_event["trade_id"]),
                        trade_event,
                    )
                for update in resting_updates.values():
                    resting_order = update["order"]
                    outbox.enqueue(
                        db,
                        "OrderUpdated",
                        "order",
                        str(resting_order.id),
                        {
                            "order_id": resting_order.id,
                            "user_id": resting_order.user_id,
                            "market_id": market_id,
                            "side": resting_order.side,
                            "status": resting_order.status,
                            "remaining_qty": str(resting_order.remaining_qty),
                            "trade_id": update["trade_id"],
                            "reason": "TRADE",
                        },
                    )
                outbox.enqueue(
                    db,
                    "MarketUpdated",
                    "market",
                    str(market_id),
                    {"market_id": market_id, "symbol": market.symbol},
                )

                db.commit()
                logger.info(
                    "order_placed",
                    extra={
                        "order_id": order.id,
                        "user_id": user_id,
                        "market_id": market_id,
                        "side": side,
                        "status": order.status,
                        "qty": str(qty),
                        "price": str(price),
                        "trades": len(event_trades),
                    },
                )
                metrics.ORDER_PLACEMENTS.labels(
                    side=side, status=order.status
                ).inc()
                if order.status == "FILLED":
                    metrics.ORDER_FILLS.labels(side=side).inc()
                for update in resting_updates.values():
                    resting_order = update["order"]
                    if resting_order.status == "FILLED":
                        metrics.ORDER_FILLS.labels(side=resting_order.side).inc()
                if event_trades:
                    metrics.TRADES.labels(market=market.symbol).inc(len(event_trades))
            except IntegrityError as exc:
                db.rollback()
                logger.warning(
                    "order_place_integrity_error",
                    extra={"user_id": user_id, "market_id": market_id},
                    exc_info=True,
                )
                if book_touched:
                    self.rebuild(db)
                if idempotency_key is not None:
                    existing = db.scalar(
                        select(Order).where(
                            Order.user_id == user_id,
                            Order.idempotency_key == idempotency_key,
                        )
                    )
                    if existing is not None:
                        logger.info(
                            "order_idempotent_replay_after_conflict",
                            extra={"user_id": user_id, "order_id": existing.id},
                        )
                        return self._replay(
                            existing, market_id, side, qty, price, request_hash
                        )
                raise ExchangeError(
                    "Order could not be persisted due to a concurrent change", 409
                ) from exc
            except Exception:
                db.rollback()
                logger.exception(
                    "order_place_failed",
                    extra={"user_id": user_id, "market_id": market_id},
                )
                if book_touched:
                    # The in-memory book may have advanced; rebuild it from the
                    # committed database state so both stay consistent.
                    self.rebuild(db)
                raise

            assert order is not None
            db.refresh(order)
            invalidate_market_cache(market_id)
            return order

    def cancel(self, db: Session, user_id: int, order_id: int) -> Order:
        with exchange_lock:
            order = db.get(Order, order_id)
            if order is None:
                raise ExchangeError("Order not found", 404)
            if order.user_id != user_id:
                raise ExchangeError("Cannot cancel another user's order", 403)
            if order.status not in ("OPEN", "PARTIAL"):
                raise ExchangeError(f"Cannot cancel order in status {order.status}")

            market = db.get(Market, order.market_id)
            if market is None:
                raise ExchangeError("Market not found", 404)

            remaining = Decimal(order.remaining_qty)
            asset = market.quote_asset if order.side == "BUY" else market.base_asset
            unlock = remaining * Decimal(order.price) if order.side == "BUY" else remaining

            try:
                account = self._account(db, user_id, asset, for_update=True)

                removed = self.engine.cancel(market.symbol, order.id)
                if not removed:
                    # The book is a derived cache; rebuild and retry before failing.
                    self.rebuild(db)
                    removed = self.engine.cancel(market.symbol, order.id)
                    if not removed:
                        raise ExchangeError(
                            "Order is not present in the matching book", 409
                        )

                account.locked = Decimal(account.locked) - unlock
                account.version += 1
                order.status = "CANCELLED"
                self._ledger(
                    db, user_id, asset, "LOCKED", "UNRESERVE", -unlock,
                    f"order:{order.id}", "Order cancelled",
                )
                outbox.enqueue(
                    db,
                    "OrderCancelled",
                    "order",
                    str(order.id),
                    {
                        "order_id": order.id,
                        "user_id": user_id,
                        "market_id": order.market_id,
                    },
                )
                outbox.enqueue(
                    db,
                    "MarketUpdated",
                    "market",
                    str(order.market_id),
                    {"market_id": order.market_id, "symbol": market.symbol},
                )
                db.commit()
                logger.info(
                    "order_cancelled",
                    extra={
                        "order_id": order.id,
                        "user_id": user_id,
                        "market_id": order.market_id,
                        "side": order.side,
                        "unlocked": str(unlock),
                    },
                )
                metrics.ORDER_CANCELLATIONS.labels(side=order.side).inc()
            except ExchangeError:
                db.rollback()
                self.rebuild(db)
                raise
            except Exception:
                db.rollback()
                logger.exception(
                    "order_cancel_failed",
                    extra={"order_id": order_id, "user_id": user_id},
                )
                self.rebuild(db)
                raise

            db.refresh(order)
            invalidate_market_cache(order.market_id)
            return order

    def rebuild(self, db: Session) -> None:
        self.engine.reset()
        rows = db.scalars(
            select(Order)
            .where(Order.status.in_(["OPEN", "PARTIAL"]))
            .order_by(Order.id.asc())
        ).all()
        for order in rows:
            market = db.get(Market, order.market_id)
            self.engine.restore(
                market.symbol,
                order.id,
                order.user_id,
                order.side,
                order.price,
                order.remaining_qty,
                order.id,
            )
        logger.debug("order_book_rebuilt", extra={"resting_orders": len(rows)})
