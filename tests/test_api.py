def test_health_and_markets(client):
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert "redis" in health["services"]
    assert "rabbitmq" in health["services"]
    markets = client.get("/markets").json()
    assert markets[0]["symbol"] == "BTC-INR"


def test_limit_order_then_cancel_unlocks_funds(client):
    response = client.post("/markets/1/orders", headers={"X-User-ID": "1"},
                           json={"side": "BUY", "qty": "0.1", "price": "100"})
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "OPEN"
    accounts = client.get("/accounts", headers={"X-User-ID": "1"}).json()
    inr = next(a for a in accounts if a["asset"] == "INR")
    assert float(inr["locked"]) == 10.0
    cancelled = client.delete(f"/orders/{order['id']}", headers={"X-User-ID": "1"})
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    accounts = client.get("/accounts", headers={"X-User-ID": "1"}).json()
    inr = next(a for a in accounts if a["asset"] == "INR")
    assert float(inr["locked"]) == 0.0



def test_trade_and_balance_updates(client):
    ask = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "2"},
        json={"side": "SELL", "qty": "0.5", "price": "100"},
    )
    assert ask.status_code == 201, ask.text

    bid = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "1"},
        json={"side": "BUY", "qty": "0.2", "price": "100"},
    )
    assert bid.status_code == 201, bid.text
    assert bid.json()["status"] == "FILLED"

    trades = client.get("/markets/1/trades").json()
    assert len(trades) == 1
    assert float(trades[0]["quantity"]) == 0.2
    assert float(trades[0]["price"]) == 100.0

    # Verify buyer's balances (user 1).
    buyer_accounts = client.get(
        "/accounts", headers={"X-User-ID": "1"}
    ).json()
    buyer_btc = next(a for a in buyer_accounts if a["asset"] == "BTC")
    buyer_inr = next(a for a in buyer_accounts if a["asset"] == "INR")

    assert float(buyer_btc["balance"]) == 10.2
    assert float(buyer_inr["balance"]) == 9_999_980.0

    # Verify seller's balances (user 2).
    seller_accounts = client.get(
        "/accounts", headers={"X-User-ID": "2"}
    ).json()
    seller_btc = next(a for a in seller_accounts if a["asset"] == "BTC")
    seller_inr = next(a for a in seller_accounts if a["asset"] == "INR")

    assert float(seller_btc["balance"]) == 9.8
    assert float(seller_inr["balance"]) == 10_000_020.0



def test_rejects_insufficient_balance(client):
    response = client.post("/markets/1/orders", headers={"X-User-ID": "1"},
                           json={"side": "BUY", "qty": "100", "price": "1000000"})
    assert response.status_code == 400


def test_two_users_partial_fill_then_cancel_releases_remaining_reserve(client):
    # Bob places an ask; Alice crosses it for only part of Bob's quantity.
    ask = client.post("/markets/1/orders", headers={"X-User-ID": "2"},
                      json={"side": "SELL", "qty": "0.5", "price": "100"})
    assert ask.status_code == 201, ask.text
    bid = client.post("/markets/1/orders", headers={"X-User-ID": "1"},
                      json={"side": "BUY", "qty": "0.2", "price": "100"})
    assert bid.status_code == 201, bid.text
    assert bid.json()["status"] == "FILLED"
    assert ask.json()["id"] != bid.json()["id"]
    # Bob's ask remains open for 0.3 BTC and can be cancelled by Bob.
    orders = client.get("/orders", headers={"X-User-ID": "2"}).json()
    resting = next(o for o in orders if o["id"] == ask.json()["id"])
    assert resting["status"] == "PARTIAL"
    assert float(resting["remaining_qty"]) == 0.3
    cancelled = client.delete(f"/orders/{resting['id']}", headers={"X-User-ID": "2"})
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    accounts = client.get("/accounts", headers={"X-User-ID": "2"}).json()
    btc = next(a for a in accounts if a["asset"] == "BTC")
    assert float(btc["locked"]) == 0.0


def test_trade_and_cancel_create_correct_ledger_entries(client):
    # User 2 sells 0.5 BTC at 100 INR.
    ask = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "2"},
        json={"side": "SELL", "qty": "0.5", "price": "100"},
    )
    assert ask.status_code == 201, ask.text

    # User 1 buys 0.2 BTC, partially filling the sell order.
    bid = client.post(
        "/markets/1/orders",
        headers={"X-User-ID": "1"},
        json={"side": "BUY", "qty": "0.2", "price": "100"},
    )
    assert bid.status_code == 201, bid.text

    # Cancel the seller's remaining 0.3 BTC.
    cancelled = client.delete(
        f"/orders/{ask.json()['id']}",
        headers={"X-User-ID": "2"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    buyer_ledger = client.get(
        "/ledger", headers={"X-User-ID": "1"}
    ).json()

    buyer_trade_entries = [
        entry for entry in buyer_ledger
        if entry["reference"] == "trade:1"
    ]

    assert {
        (entry["asset"], entry["dimension"], entry["entry_type"], float(entry["amount"]))
        for entry in buyer_trade_entries
    } == {
        ("INR", "LOCKED", "LOCK_RELEASE", -20.0),
        ("INR", "BALANCE", "TRADE_DEBIT", -20.0),
        ("BTC", "BALANCE", "TRADE_CREDIT", 0.2),
    }

    seller_ledger = client.get(
        "/ledger", headers={"X-User-ID": "2"}
    ).json()

    seller_trade_entries = [
        entry for entry in seller_ledger
        if entry["reference"] == "trade:1"
    ]

    assert {
        (entry["asset"], entry["dimension"], entry["entry_type"], float(entry["amount"]))
        for entry in seller_trade_entries
    } == {
        ("BTC", "LOCKED", "LOCK_RELEASE", -0.2),
        ("BTC", "BALANCE", "TRADE_DEBIT", -0.2),
        ("INR", "BALANCE", "TRADE_CREDIT", 20.0),
    }

    seller_unreserve_entries = [
        entry for entry in seller_ledger
        if entry["reference"] == f"order:{ask.json()['id']}"
        and entry["entry_type"] == "UNRESERVE"
    ]

    assert len(seller_unreserve_entries) == 1
    assert seller_unreserve_entries[0]["dimension"] == "LOCKED"
    assert float(seller_unreserve_entries[0]["amount"]) == -0.3


def test_idempotency_key_reuses_existing_order(client):
    headers = {
        "X-User-ID": "1",
        "Idempotency-Key": "buy-btc-request-001",
    }
    payload = {"side": "BUY", "qty": "0.1", "price": "100"}

    first = client.post(
        "/markets/1/orders", headers=headers, json=payload
    )
    second = client.post(
        "/markets/1/orders", headers=headers, json=payload
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]

    accounts = client.get(
        "/accounts", headers={"X-User-ID": "1"}
    ).json()
    inr = next(a for a in accounts if a["asset"] == "INR")
    assert float(inr["locked"]) == 10.0

    orders = client.get(
        "/orders", headers={"X-User-ID": "1"}
    ).json()
    assert len([o for o in orders if o["id"] == first.json()["id"]]) == 1


def test_idempotency_key_rejects_different_order(client):
    headers = {
        "X-User-ID": "1",
        "Idempotency-Key": "buy-btc-request-002",
    }

    first = client.post(
        "/markets/1/orders",
        headers=headers,
        json={"side": "BUY", "qty": "0.1", "price": "100"},
    )
    second = client.post(
        "/markets/1/orders",
        headers=headers,
        json={"side": "BUY", "qty": "0.2", "price": "100"},
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 409, second.text


def test_different_idempotency_keys_create_separate_orders(client):
    payload = {"side": "BUY", "qty": "0.1", "price": "100"}

    first = client.post(
        "/markets/1/orders",
        headers={
            "X-User-ID": "1",
            "Idempotency-Key": "buy-btc-request-003",
        },
        json=payload,
    )
    second = client.post(
        "/markets/1/orders",
        headers={
            "X-User-ID": "1",
            "Idempotency-Key": "buy-btc-request-004",
        },
        json=payload,
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["id"] != second.json()["id"]

    accounts = client.get(
        "/accounts", headers={"X-User-ID": "1"}
    ).json()
    inr = next(a for a in accounts if a["asset"] == "INR")
    assert float(inr["locked"]) == 20.0
