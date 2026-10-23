from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.domain.models import LedgerEntry, Order, OutboxEvent, UserAccount
from app.services import outbox
from app.services.runtime import matching_engine, order_service


def test_failure_after_match_rolls_back_and_rebuilds_book(db, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("simulated outbox failure")

    monkeypatch.setattr(outbox, "enqueue", explode)

    with pytest.raises(RuntimeError, match="simulated outbox failure"):
        order_service.place(db, 1, 1, "BUY", "0.1", "100")

    db.rollback()
    assert db.scalar(select(func.count(Order.id))) == 0
    assert db.scalar(
        select(func.count(LedgerEntry.id)).where(LedgerEntry.entry_type == "RESERVE")
    ) == 0
    account = db.scalar(
        select(UserAccount).where(
            UserAccount.user_id == 1, UserAccount.asset == "INR"
        )
    )
    assert Decimal(account.locked) == 0
    assert matching_engine.snapshot() == {}


def test_order_and_outbox_commit_together(db):
    order = order_service.place(db, 1, 1, "BUY", "0.1", "100")

    events = db.scalars(select(OutboxEvent)).all()
    assert order.id is not None
    assert {event.event_type for event in events} >= {"OrderPlaced", "MarketUpdated"}
    assert all(event.published_at is None for event in events)


def test_cancel_failure_restores_the_book(db, monkeypatch):
    order = order_service.place(db, 2, 1, "SELL", "1", "100")
    order_id = order.id
    assert any(
        book_order.order_id == order_id
        for book_order in matching_engine.snapshot()["BTC-INR"]
    )

    def explode(*args, **kwargs):
        raise RuntimeError("simulated outbox failure")

    monkeypatch.setattr(outbox, "enqueue", explode)

    with pytest.raises(RuntimeError, match="simulated outbox failure"):
        order_service.cancel(db, 2, order_id)

    db.rollback()
    refreshed = db.get(Order, order_id)
    assert refreshed.status == "OPEN"
    account = db.scalar(
        select(UserAccount).where(
            UserAccount.user_id == 2, UserAccount.asset == "BTC"
        )
    )
    assert Decimal(account.locked) == Decimal(1)
    assert any(
        book_order.order_id == order_id
        for book_order in matching_engine.snapshot()["BTC-INR"]
    )


def test_cancel_is_atomic_with_unreserve_and_event(db):
    order = order_service.place(db, 1, 1, "BUY", "0.1", "100")
    order_id = order.id

    cancelled = order_service.cancel(db, 1, order_id)

    assert cancelled.status == "CANCELLED"
    account = db.scalar(
        select(UserAccount).where(
            UserAccount.user_id == 1, UserAccount.asset == "INR"
        )
    )
    assert Decimal(account.locked) == 0
    events = db.scalars(
        select(OutboxEvent).where(OutboxEvent.aggregate_id == str(order_id))
    ).all()
    assert {event.event_type for event in events} >= {"OrderPlaced", "OrderCancelled"}
