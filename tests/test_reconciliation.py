from decimal import Decimal

from sqlalchemy import select

from app.domain.models import UserAccount
from app.services.reconciliation import reconcile
from app.services.runtime import matching_engine


def _place(client, user_id, side, qty, price):
    return client.post(
        "/markets/1/orders",
        headers={"X-User-ID": str(user_id)},
        json={"side": side, "qty": qty, "price": price},
    )


def test_reconciliation_passes_after_trades_and_cancel(client, db):
    assert _place(client, 2, "SELL", "0.5", "100").status_code == 201
    bid = _place(client, 1, "BUY", "0.2", "100")
    assert bid.status_code == 201
    assert _place(client, 2, "SELL", "0.1", "101").status_code == 201

    result = reconcile(db, matching_engine)
    assert result["ok"], result["problems"]


def test_reconciliation_detects_a_stale_book(client, db):
    assert _place(client, 2, "SELL", "0.5", "100").status_code == 201
    matching_engine.reset()

    result = reconcile(db, matching_engine)
    assert result["ok"] is False
    assert any("missing from book" in problem for problem in result["problems"])


def test_reconciliation_detects_balance_corruption(client, db):
    assert _place(client, 1, "BUY", "0.1", "100").status_code == 201

    account = db.scalar(
        select(UserAccount).where(
            UserAccount.user_id == 1, UserAccount.asset == "INR"
        )
    )
    account.balance = Decimal(account.balance) + Decimal(1)
    db.commit()

    result = reconcile(db, matching_engine)
    assert result["ok"] is False
    assert any("balance does not match" in problem for problem in result["problems"])
