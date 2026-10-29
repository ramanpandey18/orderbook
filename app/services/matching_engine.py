"""Deterministic price-time-priority matching logic.

The engine owns only in-memory book state. Database writes are orchestrated by OrderService.
Run one API worker only. On startup the book is rebuilt from persisted OPEN/PARTIAL orders.
"""
import logging
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from threading import RLock

logger = logging.getLogger(__name__)


@dataclass
class BookOrder:
    order_id: int
    user_id: int
    side: str
    price: Decimal
    remaining_qty: Decimal
    sequence: int


@dataclass
class Match:
    buy: BookOrder
    sell: BookOrder
    qty: Decimal
    price: Decimal
    buy_remaining_after: Decimal
    sell_remaining_after: Decimal


class MatchingEngine:
    def __init__(self) -> None:
        self._bids: dict[str, list[BookOrder]] = defaultdict(list)
        self._asks: dict[str, list[BookOrder]] = defaultdict(list)
        self._sequence = 0
        self._lock = RLock()

    def reset(self) -> None:
        with self._lock:
            self._bids.clear()
            self._asks.clear()
            self._sequence = 0
        logger.debug("matching_engine_reset")

    def restore(self, market: str, order_id: int, user_id: int, side: str,
                price: Decimal, remaining_qty: Decimal, sequence: int | None = None) -> None:
        with self._lock:
            self._sequence = max(self._sequence + 1, sequence or 0)
            item = BookOrder(order_id, user_id, side, Decimal(price), Decimal(remaining_qty), self._sequence)
            (self._bids if side == "BUY" else self._asks)[market].append(item)
            self._sort(market)
        logger.debug(
            "matching_engine_order_restored",
            extra={"market": market, "order_id": order_id, "side": side},
        )

    def _sort(self, market: str) -> None:
        self._bids[market].sort(key=lambda o: (-o.price, o.sequence))
        self._asks[market].sort(key=lambda o: (o.price, o.sequence))

    def submit(self, market: str, incoming: BookOrder) -> list[Match]:
        """Match incoming order against best opposite price; maker price is trade price."""
        with self._lock:
            self._sequence += 1
            incoming.sequence = self._sequence
            opposite = self._asks[market] if incoming.side == "BUY" else self._bids[market]
            own = self._bids[market] if incoming.side == "BUY" else self._asks[market]
            matches: list[Match] = []
            while incoming.remaining_qty > 0 and opposite:
                maker = opposite[0]
                crosses = incoming.price >= maker.price if incoming.side == "BUY" else incoming.price <= maker.price
                if not crosses:
                    break
                traded = min(incoming.remaining_qty, maker.remaining_qty)
                incoming.remaining_qty -= traded
                maker.remaining_qty -= traded
                buy, sell = (incoming, maker) if incoming.side == "BUY" else (maker, incoming)
                matches.append(Match(buy, sell, traded, maker.price,
                                     buy.remaining_qty, sell.remaining_qty))
                if maker.remaining_qty == 0:
                    opposite.pop(0)
            if incoming.remaining_qty > 0:
                own.append(incoming)
                self._sort(market)
            logger.debug(
                "matching_engine_submitted",
                extra={
                    "market": market,
                    "order_id": incoming.order_id,
                    "side": incoming.side,
                    "matches": len(matches),
                    "remaining_qty": str(incoming.remaining_qty),
                },
            )
            return matches

    def cancel(self, market: str, order_id: int) -> bool:
        with self._lock:
            for book in (self._bids[market], self._asks[market]):
                for item in list(book):
                    if item.order_id == order_id:
                        book.remove(item)
                        logger.debug(
                            "matching_engine_order_cancelled",
                            extra={"market": market, "order_id": order_id},
                        )
                        return True
            logger.warning(
                "matching_engine_order_not_found",
                extra={"market": market, "order_id": order_id},
            )
            return False

    def snapshot(self) -> dict[str, list[BookOrder]]:
        """Return a copy of every resting order, keyed by market symbol."""
        with self._lock:
            result: dict[str, list[BookOrder]] = {}
            for symbol in set(self._bids) | set(self._asks):
                result[symbol] = list(self._bids[symbol]) + list(self._asks[symbol])
            return result

    def depth(self, market: str, limit: int = 20) -> dict:
        with self._lock:
            def aggregate(book, reverse=False):
                levels: dict[Decimal, Decimal] = defaultdict(Decimal)
                for order in book:
                    levels[order.price] += order.remaining_qty
                prices = sorted(levels, reverse=reverse)[:limit]
                return [{"price": p, "qty": levels[p]} for p in prices]
            return {"bids": aggregate(self._bids[market], True), "asks": aggregate(self._asks[market])}
