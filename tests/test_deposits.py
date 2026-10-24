from sqlalchemy import select

from app.core.config import settings
from app.domain.models import OutboxEvent


def _deposit_headers(auth_headers, user_id: int, key: str) -> dict[str, str]:
    return {**auth_headers(user_id), "Idempotency-Key": key}


def test_deposit_credits_balance_and_ledger(client, auth_headers, db):
    response = client.post(
        "/accounts/INR/deposits",
        headers=_deposit_headers(auth_headers, 1, "deposit-1"),
        json={"amount": "1000"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["asset"] == "INR"
    assert body["amount"] == "1000.00000000"
    assert body["balance"] == "10001000.00000000"

    accounts = client.get("/accounts", headers=auth_headers(1)).json()
    inr = next(account for account in accounts if account["asset"] == "INR")
    assert inr["balance"] == "10001000.00000000"

    ledger = client.get("/ledger", headers=auth_headers(1)).json()
    entry = next(
        row
        for row in ledger
        if row["reference"] == f"deposit:{body['id']}"
    )
    assert entry["dimension"] == "BALANCE"
    assert entry["entry_type"] == "DEPOSIT"
    assert float(entry["amount"]) == 1000.0

    event = db.scalar(
        select(OutboxEvent).where(
            OutboxEvent.event_type == "DepositCompleted",
            OutboxEvent.aggregate_id == str(body["id"]),
        )
    )
    assert event is not None
    assert event.payload["asset"] == "INR"
    assert float(event.payload["amount"]) == 1000.0


def test_deposit_is_idempotent(client, auth_headers):
    headers = _deposit_headers(auth_headers, 1, "deposit-2")
    first = client.post(
        "/accounts/INR/deposits",
        headers=headers,
        json={"amount": "1000"},
    )
    assert first.status_code == 201, first.text

    replay = client.post(
        "/accounts/INR/deposits",
        headers=headers,
        json={"amount": "1000"},
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["balance"] == "10001000.00000000"

    conflict = client.post(
        "/accounts/INR/deposits",
        headers=headers,
        json={"amount": "2000"},
    )
    assert conflict.status_code == 409

    accounts = client.get("/accounts", headers=auth_headers(1)).json()
    inr = next(account for account in accounts if account["asset"] == "INR")
    assert inr["balance"] == "10001000.00000000"


def test_deposit_requires_auth_and_idempotency_key(client, auth_headers):
    missing_auth = client.post(
        "/accounts/INR/deposits",
        headers={"Idempotency-Key": "deposit-3"},
        json={"amount": "1000"},
    )
    assert missing_auth.status_code == 401

    missing_key = client.post(
        "/accounts/INR/deposits",
        headers=auth_headers(1),
        json={"amount": "1000"},
    )
    assert missing_key.status_code == 422


def test_deposit_rejects_invalid_amount_and_asset(client, auth_headers):
    zero = client.post(
        "/accounts/INR/deposits",
        headers=_deposit_headers(auth_headers, 1, "deposit-4"),
        json={"amount": "0"},
    )
    assert zero.status_code == 422

    too_large = client.post(
        "/accounts/INR/deposits",
        headers=_deposit_headers(auth_headers, 1, "deposit-5"),
        json={"amount": str(settings.max_deposit_amount + 1)},
    )
    assert too_large.status_code == 422

    unsupported = client.post(
        "/accounts/USD/deposits",
        headers=_deposit_headers(auth_headers, 1, "deposit-6"),
        json={"amount": "1000"},
    )
    assert unsupported.status_code == 404


def test_registered_user_can_deposit_and_trade(client):
    registered = client.post(
        "/auth/register",
        json={
            "name": "Trader",
            "email": "trader@example.com",
            "password": "strong-pass-123",
        },
    )
    assert registered.status_code == 201, registered.text

    login = client.post(
        "/auth/token",
        json={"email": "trader@example.com", "password": "strong-pass-123"},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    for asset, amount in (("INR", "100000"), ("BTC", "1")):
        deposited = client.post(
            f"/accounts/{asset}/deposits",
            headers={**headers, "Idempotency-Key": f"trader-{asset.lower()}"},
            json={"amount": amount},
        )
        assert deposited.status_code == 201, deposited.text

    placed = client.post(
        "/markets/1/orders",
        headers=headers,
        json={"side": "BUY", "qty": "0.1", "price": "100"},
    )
    assert placed.status_code == 201, placed.text
    assert placed.json()["status"] == "OPEN"

    accounts = client.get("/accounts", headers=headers).json()
    inr = next(account for account in accounts if account["asset"] == "INR")
    assert inr["balance"] == "100000.00000000"
    assert inr["locked"] == "10.00000000"
