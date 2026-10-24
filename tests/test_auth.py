from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt

from app.core.config import settings


def _bearer(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def test_register_login_and_me(client):
    registered = client.post(
        "/auth/register",
        json={
            "name": "Alice",
            "email": "Alice@Example.com",
            "password": "strong-pass-123",
        },
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["email"] == "alice@example.com"

    login = client.post(
        "/auth/token",
        json={"email": "alice@example.com", "password": "strong-pass-123"},
    )
    assert login.status_code == 200, login.text
    tokens = login.json()
    assert tokens["token_type"] == "bearer"

    me = client.get("/auth/me", headers=_bearer(tokens["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["name"] == "Alice"
    assert me.json()["role"] == "USER"

    accounts = client.get("/accounts", headers=_bearer(tokens["access_token"]))
    assert accounts.status_code == 200
    assert {account["asset"] for account in accounts.json()} == {"BTC", "INR"}
    assert all(float(account["balance"]) == 0.0 for account in accounts.json())


def test_duplicate_registration_is_rejected(client):
    payload = {
        "name": "Alice",
        "email": "alice@example.com",
        "password": "strong-pass-123",
    }
    assert client.post("/auth/register", json=payload).status_code == 201
    duplicate = client.post("/auth/register", json=payload)
    assert duplicate.status_code == 409


def test_login_rejects_bad_credentials(client):
    assert (
        client.post(
            "/auth/token",
            json={"email": "harrie@example.com", "password": "wrong-password"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/token",
            json={"email": "nobody@example.com", "password": "whatever"},
        ).status_code
        == 401
    )


def test_missing_invalid_expired_and_wrong_type_tokens_are_rejected(client):
    missing = client.get("/accounts")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"

    invalid = client.get("/accounts", headers=_bearer("not-a-jwt"))
    assert invalid.status_code == 401

    now = datetime.now(UTC)
    expired = jwt.encode(
        {
            "sub": "1",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(hours=1)).timestamp()),
            "jti": str(uuid4()),
            "type": "access",
            "token_version": 1,
            "role": "USER",
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/accounts", headers=_bearer(expired)).status_code == 401

    login = client.post(
        "/auth/token",
        json={"email": "harrie@example.com", "password": "demo-password"},
    )
    refresh_as_access = login.json()["refresh_token"]
    assert client.get("/accounts", headers=_bearer(refresh_as_access)).status_code == 401


def test_refresh_rotation_and_reuse_detection(client):
    login = client.post(
        "/auth/token",
        json={"email": "harrie@example.com", "password": "demo-password"},
    )
    first_refresh = login.json()["refresh_token"]

    rotated = client.post("/auth/refresh", json={"refresh_token": first_refresh})
    assert rotated.status_code == 200, rotated.text
    second_refresh = rotated.json()["refresh_token"]
    assert second_refresh != first_refresh

    reused = client.post("/auth/refresh", json={"refresh_token": first_refresh})
    assert reused.status_code == 401

    after_family_revocation = client.post(
        "/auth/refresh", json={"refresh_token": second_refresh}
    )
    assert after_family_revocation.status_code == 401


def test_logout_all_invalidates_access_and_refresh_tokens(client):
    login = client.post(
        "/auth/token",
        json={"email": "harrie@example.com", "password": "demo-password"},
    )
    tokens = login.json()
    headers = _bearer(tokens["access_token"])

    assert client.get("/auth/me", headers=headers).status_code == 200
    assert client.post("/auth/logout-all", headers=headers).status_code == 204
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert (
        client.post(
            "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        ).status_code
        == 401
    )


def test_demo_identity_header_is_disabled_by_default(client, monkeypatch):
    monkeypatch.setattr(settings, "allow_demo_identity", False)
    response = client.get("/accounts", headers={"X-User-ID": "1"})
    assert response.status_code == 401


def test_malformed_authorization_does_not_fall_back_to_demo_identity(client):
    response = client.get(
        "/accounts",
        headers={"Authorization": "Basic abc", "X-User-ID": "1"},
    )
    assert response.status_code == 401


def test_logout_revokes_refresh_family(client):
    login = client.post(
        "/auth/token",
        json={"email": "harrie@example.com", "password": "demo-password"},
    )
    tokens = login.json()

    assert (
        client.post(
            "/auth/logout",
            headers=_bearer(tokens["access_token"]),
            json={"refresh_token": tokens["refresh_token"]},
        ).status_code
        == 204
    )
    assert (
        client.post(
            "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        ).status_code
        == 401
    )


def test_users_cannot_cancel_each_others_orders(client, auth_headers):
    placed = client.post(
        "/markets/1/orders",
        headers=auth_headers(1),
        json={"side": "BUY", "qty": "0.1", "price": "100"},
    )
    assert placed.status_code == 201, placed.text

    cancelled = client.delete(
        f"/orders/{placed.json()['id']}", headers=auth_headers(2)
    )
    assert cancelled.status_code == 403
