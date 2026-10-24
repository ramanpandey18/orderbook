from decimal import Decimal

from prometheus_client import REGISTRY
from sqlalchemy import select

from app.domain.models import LedgerEntry, Order, OutboxEvent, Trade


def _sample(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_price_improvement_final_metrics_and_order_updates(client, auth_headers, db):
    harrie = auth_headers(1)
    bonnie = auth_headers(2)

    before = {
        "buy_fills": _sample("exchange_order_fills_total", {"side": "BUY"}),
        "sell_fills": _sample("exchange_order_fills_total", {"side": "SELL"}),
        "buy_open": _sample(
            "exchange_order_placements_total",
            {"side": "BUY", "status": "OPEN"},
        ),
        "sell_partial": _sample(
            "exchange_order_placements_total",
            {"side": "SELL", "status": "PARTIAL"},
        ),
        "buy_filled": _sample(
            "exchange_order_placements_total",
            {"side": "BUY", "status": "FILLED"},
        ),
    }

    first_buy = client.post(
        "/markets/1/orders",
        headers=harrie,
        json={"side": "BUY", "qty": "0.1", "price": "100000"},
    )
    assert first_buy.status_code == 201, first_buy.text

    sell = client.post(
        "/markets/1/orders",
        headers=bonnie,
        json={"side": "SELL", "qty": "0.2", "price": "100000"},
    )
    assert sell.status_code == 201, sell.text

    second_buy = client.post(
        "/markets/1/orders",
        headers=harrie,
        json={"side": "BUY", "qty": "0.1", "price": "120000"},
    )
    assert second_buy.status_code == 201, second_buy.text
    assert second_buy.json()["status"] == "FILLED"

    orders = db.scalars(select(Order).order_by(Order.id)).all()
    assert [order.status for order in orders] == ["FILLED", "FILLED", "FILLED"]

    trades = db.scalars(select(Trade).order_by(Trade.id)).all()
    assert len(trades) == 2
    assert all(Decimal(trade.price) == Decimal(100000) for trade in trades)

    harrie_accounts = client.get("/accounts", headers=harrie).json()
    harrie_inr = next(row for row in harrie_accounts if row["asset"] == "INR")
    harrie_btc = next(row for row in harrie_accounts if row["asset"] == "BTC")
    assert harrie_inr["balance"] == "9980000.00000000"
    assert harrie_inr["locked"] == "0.00000000"
    assert harrie_btc["balance"] == "10.20000000"

    bonnie_accounts = client.get("/accounts", headers=bonnie).json()
    bonnie_inr = next(row for row in bonnie_accounts if row["asset"] == "INR")
    bonnie_btc = next(row for row in bonnie_accounts if row["asset"] == "BTC")
    assert bonnie_inr["balance"] == "10020000.00000000"
    assert bonnie_btc["balance"] == "9.80000000"

    second_trade = next(
        trade
        for trade in trades
        if trade.buy_order_id == second_buy.json()["id"]
    )
    reserve = db.scalar(
        select(LedgerEntry).where(
            LedgerEntry.user_id == 1,
            LedgerEntry.reference == f"order:{second_buy.json()['id']}",
            LedgerEntry.entry_type == "RESERVE",
        )
    )
    assert reserve is not None
    assert Decimal(reserve.amount) == Decimal("12000.00000000")

    second_trade_entries = {
        entry.entry_type: Decimal(entry.amount)
        for entry in db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.user_id == 1,
                LedgerEntry.asset == "INR",
                LedgerEntry.reference == f"trade:{second_trade.id}",
            )
        ).all()
    }
    assert second_trade_entries == {
        "LOCK_RELEASE": Decimal("-12000.00000000"),
        "TRADE_DEBIT": Decimal("-10000.00000000"),
    }

    updates = db.scalars(
        select(OutboxEvent)
        .where(OutboxEvent.event_type == "OrderUpdated")
        .order_by(OutboxEvent.id)
    ).all()
    assert {event.aggregate_id for event in updates} == {
        str(first_buy.json()["id"]),
        str(sell.json()["id"]),
    }
    assert all(event.payload["status"] == "FILLED" for event in updates)
    assert all(Decimal(event.payload["remaining_qty"]) == 0 for event in updates)
    assert all(event.payload["reason"] == "TRADE" for event in updates)
    assert all(event.payload["trade_id"] for event in updates)

    assert (
        _sample("exchange_order_fills_total", {"side": "BUY"})
        - before["buy_fills"]
        == 2.0
    )
    assert (
        _sample("exchange_order_fills_total", {"side": "SELL"})
        - before["sell_fills"]
        == 1.0
    )
    assert (
        _sample(
            "exchange_order_placements_total",
            {"side": "BUY", "status": "OPEN"},
        )
        - before["buy_open"]
        == 1.0
    )
    assert (
        _sample(
            "exchange_order_placements_total",
            {"side": "SELL", "status": "PARTIAL"},
        )
        - before["sell_partial"]
        == 1.0
    )
    assert (
        _sample(
            "exchange_order_placements_total",
            {"side": "BUY", "status": "FILLED"},
        )
        - before["buy_filled"]
        == 1.0
    )
