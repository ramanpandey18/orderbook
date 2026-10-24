from app.core.config import settings


def _place(client, headers, qty="0.01"):
    return client.post(
        "/markets/1/orders",
        headers=headers,
        json={"side": "BUY", "qty": qty, "price": "100"},
    )


def test_order_rate_limit_returns_429_with_headers(client, auth_headers):
    headers = auth_headers(1)
    for _ in range(settings.order_rate_burst):
        response = _place(client, headers)
        assert response.status_code == 201, response.text

    limited = _place(client, headers)
    assert limited.status_code == 429
    assert limited.json()["detail"] == "Rate limit exceeded"
    assert limited.headers["ratelimit-limit"] == str(settings.order_rate_burst)
    assert int(limited.headers["retry-after"]) >= 1
    assert int(limited.headers["ratelimit-remaining"]) == 0


def test_order_rate_limit_is_scoped_per_user(client, auth_headers):
    first_user = auth_headers(1)
    for _ in range(settings.order_rate_burst):
        assert _place(client, first_user).status_code == 201
    assert _place(client, first_user).status_code == 429

    second_user = auth_headers(2)
    assert _place(client, second_user).status_code == 201


def test_auth_rate_limit_is_per_ip_and_identity(client, monkeypatch):
    monkeypatch.setattr(settings, "auth_rate_burst", 3)
    monkeypatch.setattr(settings, "auth_rate_per_minute", 0.01)

    statuses = []
    for _ in range(4):
        response = client.post(
            "/auth/token",
            json={"email": "harrie@example.com", "password": "wrong-password"},
        )
        statuses.append(response.status_code)

    assert statuses[:3] == [401, 401, 401]
    assert statuses[3] == 429
