from prometheus_client import REGISTRY, Counter, Gauge, Histogram
from prometheus_client.core import GaugeMetricFamily

HTTP_REQUESTS = Counter(
    "exchange_http_requests_total",
    "HTTP requests processed by method, route template, and status code.",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "exchange_http_request_duration_seconds",
    "HTTP request latency by method and route template.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HTTP_IN_FLIGHT = Gauge(
    "exchange_http_in_flight_requests",
    "HTTP requests currently being processed.",
)

AUTH_ATTEMPTS = Counter(
    "exchange_auth_attempts_total",
    "Authentication actions by action and result.",
    ["action", "result"],
)
RATE_LIMIT_DECISIONS = Counter(
    "exchange_rate_limit_decisions_total",
    "Rate limiter decisions by scope, decision, and backend.",
    ["scope", "decision", "backend"],
)

ORDER_PLACEMENTS = Counter(
    "exchange_order_placements_total",
    "Orders placed by side and status at placement time.",
    ["side", "status"],
)
ORDER_FILLS = Counter(
    "exchange_order_fills_total",
    "Orders that reached FILLED, by side.",
    ["side"],
)
ORDER_CANCELLATIONS = Counter(
    "exchange_order_cancellations_total",
    "Orders cancelled by side.",
    ["side"],
)
TRADES = Counter(
    "exchange_trades_total",
    "Executed trades by market.",
    ["market"],
)
DEPOSITS = Counter(
    "exchange_deposits_total",
    "Completed deposits by asset.",
    ["asset"],
)

OUTBOX_EVENTS = Counter(
    "exchange_outbox_events_total",
    "Outbox publish outcomes by event type.",
    ["event_type", "result"],
)


class OutboxPendingCollector:
    """Query pending outbox depth at scrape time instead of caching it per process."""

    def collect(self):
        from sqlalchemy import func, select

        from app.db.session import SessionLocal
        from app.domain.models import OutboxEvent

        value = 0
        try:
            with SessionLocal() as db:
                value = (
                    db.scalar(
                        select(func.count())
                        .select_from(OutboxEvent)
                        .where(
                            OutboxEvent.published_at.is_(None),
                            OutboxEvent.failed_at.is_(None),
                        )
                    )
                    or 0
                )
        except Exception:
            value = 0
        yield GaugeMetricFamily(
            "exchange_outbox_pending_events",
            "Outbox events waiting to be published or retried.",
            value=value,
        )


REGISTRY.register(OutboxPendingCollector())
