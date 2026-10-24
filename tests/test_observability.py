from app.core.config import settings


def test_request_id_is_generated_and_echoed(client):
    generated = client.get("/health/live")
    assert generated.status_code == 200
    assert generated.headers["x-request-id"]

    echoed = client.get(
        "/health/live", headers={"X-Request-ID": "client-request-123"}
    )
    assert echoed.headers["x-request-id"] == "client-request-123"


def test_metrics_endpoint_exposes_http_auth_rate_limit_and_order_metrics(
    client, auth_headers
):
    headers = auth_headers(1)
    placed = client.post(
        "/markets/1/orders",
        headers=headers,
        json={"side": "BUY", "qty": "0.1", "price": "100"},
    )
    assert placed.status_code == 201, placed.text

    response = client.get("/metrics")
    assert response.status_code == 200
    body = response.text
    assert "exchange_http_requests_total" in body
    assert "exchange_http_request_duration_seconds" in body
    assert "exchange_auth_attempts_total" in body
    assert "exchange_rate_limit_decisions_total" in body
    assert "exchange_order_placements_total" in body
    assert "exchange_order_fills_total" in body
    assert "exchange_order_cancellations_total" in body
    assert "exchange_outbox_pending_events" in body


def test_metrics_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "metrics_enabled", False)
    assert client.get("/metrics").status_code == 404
