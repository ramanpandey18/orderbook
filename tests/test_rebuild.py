from app.services.runtime import matching_engine, order_service


def _snapshot():
    return {
        (symbol, order.order_id): (
            order.side,
            order.price,
            order.remaining_qty,
        )
        for symbol, orders in matching_engine.snapshot().items()
        for order in orders
    }


def test_rebuild_reproduces_the_in_memory_book(client, db):
    response = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "2"},
        json={"side": "SELL", "qty": "1", "price": "100"},
    )
    assert response.status_code == 201
    response = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "2"},
        json={"side": "SELL", "qty": "1", "price": "101"},
    )
    assert response.status_code == 201
    response = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "1"},
        json={"side": "BUY", "qty": "0.25", "price": "100"},
    )
    assert response.status_code == 201

    before = _snapshot()
    order_service.rebuild(db)
    assert _snapshot() == before
    assert len(before) == 2
