"""Cross-checks between the derived in-memory book, the database, and the ledger."""
import logging
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.models import LedgerEntry, Market, Order, UserAccount
from app.services.matching_engine import MatchingEngine

logger = logging.getLogger(__name__)


def _ledger_total(db: Session, user_id: int, asset: str, dimension: str) -> Decimal:
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
            LedgerEntry.user_id == user_id,
            LedgerEntry.asset == asset,
            LedgerEntry.dimension == dimension,
        )
    )
    return Decimal(total)


def reconcile(db: Session, engine: MatchingEngine) -> dict:
    problems: list[str] = []

    symbols = {market.id: market.symbol for market in db.scalars(select(Market)).all()}
    db_orders = {
        (symbols[order.market_id], order.id): order
        for order in db.scalars(
            select(Order).where(Order.status.in_(["OPEN", "PARTIAL"]))
        ).all()
    }
    book_orders = {
        (symbol, order.order_id): order
        for symbol, orders in engine.snapshot().items()
        for order in orders
    }

    for key in sorted(set(db_orders) - set(book_orders)):
        problems.append(f"order {key[1]} is open in DB but missing from book {key[0]}")
    for key in sorted(set(book_orders) - set(db_orders)):
        problems.append(f"order {key[1]} is in book {key[0]} but not open in DB")
    for key in sorted(set(db_orders) & set(book_orders)):
        db_order = db_orders[key]
        book_order = book_orders[key]
        if Decimal(db_order.remaining_qty) != Decimal(book_order.remaining_qty):
            problems.append(
                f"order {key[1]} remaining qty differs: "
                f"db={db_order.remaining_qty} book={book_order.remaining_qty}"
            )
        if db_order.side != book_order.side or Decimal(db_order.price) != Decimal(book_order.price):
            problems.append(f"order {key[1]} side/price differs between DB and book")

    for symbol in symbols.values():
        bids = engine.depth(symbol, limit=1)["bids"]
        asks = engine.depth(symbol, limit=1)["asks"]
        if bids and asks and bids[0]["price"] >= asks[0]["price"]:
            problems.append(f"crossed book for market {symbol}")

    for account in db.scalars(select(UserAccount)).all():
        balance = Decimal(account.balance)
        locked = Decimal(account.locked)
        if locked < 0 or balance < 0:
            problems.append(f"negative balance/locked for user {account.user_id} {account.asset}")
        if locked > balance:
            problems.append(f"locked exceeds balance for user {account.user_id} {account.asset}")
        if _ledger_total(db, account.user_id, account.asset, "BALANCE") != balance:
            problems.append(
                f"balance does not match BALANCE ledger for user "
                f"{account.user_id} {account.asset}"
            )
        if _ledger_total(db, account.user_id, account.asset, "LOCKED") != locked:
            problems.append(
                f"locked does not match LOCKED ledger for user "
                f"{account.user_id} {account.asset}"
            )

    if problems:
        logger.error(
            "reconciliation_failed",
            extra={"problem_count": len(problems), "problems": problems},
        )
    else:
        logger.info("reconciliation_passed")
    return {"ok": not problems, "problems": problems}
