from decimal import Decimal
from threading import RLock
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.models import LedgerEntry, Market, Order, Trade, UserAccount
from app.services.matching_engine import BookOrder, MatchingEngine
from app.services.integrations import invalidate_market_cache, publish_event

# Serializes order placement/cancel operations within this one process.
# This is intentionally not a distributed lock or a multi-worker solution.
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
    def _account(db: Session, user_id: int, asset: str) -> UserAccount:
        account = db.scalar(select(UserAccount).where(
            UserAccount.user_id == user_id, UserAccount.asset == asset
        ))
        if account is None:
            raise ExchangeError(f"No {asset} account for user {user_id}", 404)
        return account

    @staticmethod
    def _ledger(db, user_id, asset, entry_type, amount, reference, note=""):
        db.add(LedgerEntry(user_id=user_id, asset=asset, entry_type=entry_type,
                           amount=Decimal(amount), reference=str(reference), note=note))

    def place(self,db:Session, user_id: int, market_id: int,side: str,qty: Decimal,price: Decimal,idempotency_key: str | None = None,) -> Order:
        with exchange_lock:
            qty, price = Decimal(qty), Decimal(price)
            if idempotency_key is not None:
                existing = db.scalar(
                    select(Order).where(
                        Order.user_id == user_id,
                        Order.idempotency_key == idempotency_key,
                    )
                )

                if existing is not None:
                    same_request = (
                        existing.market_id == market_id
                        and existing.side == side
                        and existing.quantity == qty
                        and existing.price == price
                    )

                    if not same_request:
                        raise ExchangeError(
                            "Idempotency key already used for a different order",
                            409,
                        )
                    return existing
    
            market = db.get(Market, market_id)
            if market is None or market.active != "true":
                raise ExchangeError("Market not found or inactive", 404)
            
            if qty <= 0 or price <= 0:
                raise ExchangeError("qty and price must be greater than zero")
            # Reserve quote currency for bids; reserve base currency for asks.
            asset = market.quote_asset if side == "BUY" else market.base_asset
            reserve = qty * price if side == "BUY" else qty
            account = self._account(db, user_id, asset)
            if account.available < reserve:
                raise ExchangeError(f"Insufficient available {asset} balance")
            order = Order(user_id=user_id, market_id=market_id, side=side,
                          quantity=qty, remaining_qty=qty, price=price, status="OPEN", idempotency_key=idempotency_key)
            db.add(order)
            account.locked = Decimal(account.locked) + reserve
            account.version += 1
            db.flush()
            self._ledger(db, user_id, asset, "RESERVE", -reserve, f"order:{order.id}",
                         "Funds reserved for order")
            db.commit()
            db.refresh(order)

            incoming = BookOrder(order.id, user_id, side, price, qty, 0)
            matches = self.engine.submit(market.symbol, incoming)
            # The engine mutates remaining quantities. Apply all resulting accounting in one DB transaction.
            event_trades = []
            try:
                for match in matches:
                    buy_order = db.get(Order, match.buy.order_id)
                    sell_order = db.get(Order, match.sell.order_id)
                    if buy_order is None or sell_order is None:
                        raise ExchangeError("Matched order missing from database", 500)
                    buy_order.remaining_qty = match.buy_remaining_after
                    sell_order.remaining_qty = match.sell_remaining_after
                    buy_order.status = "FILLED" if match.buy_remaining_after == 0 else "PARTIAL"
                    sell_order.status = "FILLED" if match.sell_remaining_after == 0 else "PARTIAL"
                    trade = Trade(market_id=market_id, buy_order_id=buy_order.id,
                                  sell_order_id=sell_order.id, buyer_user_id=buy_order.user_id,
                                  seller_user_id=sell_order.user_id, quantity=match.qty, price=match.price)
                    db.add(trade)
                    db.flush()
                    buyer_quote = self._account(db, buy_order.user_id, market.quote_asset)
                    buyer_base = self._account(db, buy_order.user_id, market.base_asset)
                    seller_base = self._account(db, sell_order.user_id, market.base_asset)
                    seller_quote = self._account(db, sell_order.user_id, market.quote_asset)
                    cost_at_limit = match.qty * Decimal(buy_order.price)
                    actual_cost = match.qty * match.price
                    buyer_quote.locked = Decimal(buyer_quote.locked) - cost_at_limit
                    buyer_quote.balance = Decimal(buyer_quote.balance) - actual_cost
                    buyer_base.balance = Decimal(buyer_base.balance) + match.qty
                    seller_base.locked = Decimal(seller_base.locked) - match.qty
                    seller_base.balance = Decimal(seller_base.balance) - match.qty
                    seller_quote.balance = Decimal(seller_quote.balance) + actual_cost
                    # Buyer locked the limit-price amount. Subtracting that full reserve
                    # from locked while debiting actual cost automatically releases price improvement.
                    self._ledger(db, buy_order.user_id, market.quote_asset, "TRADE_DEBIT",
                                 -actual_cost, f"trade:{trade.id}")
                    self._ledger(db, buy_order.user_id, market.base_asset, "TRADE_CREDIT",
                                 match.qty, f"trade:{trade.id}")
                    self._ledger(db, sell_order.user_id, market.base_asset, "TRADE_DEBIT",
                                 -match.qty, f"trade:{trade.id}")
                    self._ledger(db, sell_order.user_id, market.quote_asset, "TRADE_CREDIT",
                                 actual_cost, f"trade:{trade.id}")
                    event_trades.append({"trade_id": trade.id, "market_id": market_id,
                                         "buy_order_id": buy_order.id, "sell_order_id": sell_order.id,
                                         "quantity": str(match.qty), "price": str(match.price)})
                    # Existing maker orders that were partially filled retain the lock for remaining qty.
                    buyer_quote.version += 1
                    buyer_base.version += 1
                    seller_base.version += 1
                    seller_quote.version += 1

                # Incoming order remainder may be resting in the book.
                order.remaining_qty = incoming.remaining_qty
                order.status = ("FILLED" if incoming.remaining_qty == 0 else
                                "PARTIAL" if matches else "OPEN")
                # The full limit-price reserve is released from `locked` for each fill above.
                # Any price improvement stays in `balance`, so it becomes available automatically.
                db.commit()
                db.refresh(order)
                invalidate_market_cache(market_id)
                publish_event("OrderPlaced", {"order_id": order.id, "user_id": user_id,
                                              "market_id": market_id, "side": side,
                                              "status": order.status, "remaining_qty": str(order.remaining_qty)})
                for trade_event in event_trades:
                    publish_event("TradeExecuted", trade_event)
                publish_event("MarketUpdated", {"market_id": market_id, "symbol": market.symbol})
            except Exception:
                db.rollback()
                # Book/database recovery requires rebuilding the in-memory book from DB.
                self.rebuild(db)
                raise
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
            self.engine.cancel(market.symbol, order.id)
            remaining = Decimal(order.remaining_qty)
            asset = market.quote_asset if order.side == "BUY" else market.base_asset
            unlock = remaining * Decimal(order.price) if order.side == "BUY" else remaining
            account = self._account(db, user_id, asset)
            account.locked = Decimal(account.locked) - unlock
            account.version += 1
            order.status = "CANCELLED"
            db.add(LedgerEntry(user_id=user_id, asset=asset, entry_type="UNRESERVE",
                               amount=unlock, reference=f"order:{order.id}", note="Order cancelled"))
            db.commit()
            db.refresh(order)
            invalidate_market_cache(order.market_id)
            publish_event("OrderCancelled", {"order_id": order.id, "user_id": user_id,
                                             "market_id": order.market_id})
            publish_event("MarketUpdated", {"market_id": order.market_id, "symbol": market.symbol})
            return order

    def rebuild(self, db: Session) -> None:
        self.engine.reset()
        rows = db.scalars(select(Order).where(Order.status.in_(["OPEN", "PARTIAL"]))
                          .order_by(Order.id.asc())).all()
        for order in rows:
            market = db.get(Market, order.market_id)
            self.engine.restore(market.symbol, order.id, order.user_id, order.side,
                                order.price, order.remaining_qty, order.id)
