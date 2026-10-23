from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.db.session import SessionLocal
from app.domain.models import Order, UserAccount
from app.services.order_service import ExchangeError, OrderService
from app.services.runtime import order_service


def _attempt(key: str):
    with SessionLocal() as db:
        order = order_service.place(
            db, 1, 1, "BUY", "0.1", "100", idempotency_key=key
        )
        return order.id


def test_concurrent_same_key_returns_one_order(client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _attempt("race-key-1"), range(2)))

    assert len(set(results)) == 1
    with SessionLocal() as db:
        count = db.scalar(
            select(func.count(Order.id)).where(
                Order.idempotency_key == "race-key-1"
            )
        )
    assert count == 1


def test_integrity_error_race_replays_the_original_order(client, monkeypatch):
    with SessionLocal() as db:
        first = order_service.place(
            db, 1, 1, "BUY", "0.1", "100", idempotency_key="dup-key"
        )
        first_id = first.id

    with SessionLocal() as db:
        original_scalar = db.scalar
        skipped = {"done": False}

        def flaky_scalar(statement, *args, **kwargs):
            if (
                not skipped["done"]
                and statement.column_descriptions[0].get("entity") is Order
            ):
                # Simulate a concurrent request that missed the pre-check.
                skipped["done"] = True
                return None
            return original_scalar(statement, *args, **kwargs)

        monkeypatch.setattr(db, "scalar", flaky_scalar)
        replayed = order_service.place(
            db, 1, 1, "BUY", "0.1", "100", idempotency_key="dup-key"
        )

    assert replayed.id == first_id


def test_request_hash_rejects_key_reuse_with_different_payload(client):
    with SessionLocal() as db:
        first = order_service.place(
            db, 1, 1, "BUY", "0.1", "100", idempotency_key="hash-key"
        )
        assert first.request_hash == OrderService.request_hash(
            1, "BUY", Decimal("0.1"), Decimal(100)
        )

        with pytest.raises(ExchangeError) as exc:
            order_service.place(
                db, 1, 1, "BUY", "0.2", "100", idempotency_key="hash-key"
            )
    assert exc.value.status_code == 409


def test_database_check_constraint_blocks_overspending(client):
    with SessionLocal() as db:
        account = db.scalar(
            select(UserAccount).where(
                UserAccount.user_id == 1, UserAccount.asset == "INR"
            )
        )
        account.locked = Decimal(account.balance) + Decimal(1)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    with SessionLocal() as db:
        account = db.scalar(
            select(UserAccount).where(
                UserAccount.user_id == 1, UserAccount.asset == "INR"
            )
        )
        assert Decimal(account.locked) == 0


def test_two_orders_cannot_spend_same_balance(client):
    def attempt(_):
        with SessionLocal() as db:
            try:
                order = order_service.place(db, 1, 1, "BUY", "6", "1000000")
                return ("ok", order.id)
            except Exception as exc:
                return ("error", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))

    assert sum(1 for status, _ in results if status == "ok") == 1

    with SessionLocal() as db:
        account = db.scalar(
            select(UserAccount).where(
                UserAccount.user_id == 1, UserAccount.asset == "INR"
            )
        )
        assert Decimal(account.locked) <= Decimal(account.balance)
        assert Decimal(account.locked) == Decimal(6000000)
