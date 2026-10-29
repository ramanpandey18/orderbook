"""Transactional outbox.

Events are written to the database in the same transaction as the business
change, then published by a separate worker. Delivery is at-least-once, so
consumers must deduplicate on ``event_id``.
"""
import logging
import random
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import metrics
from app.domain.models import OutboxEvent
from app.services.integrations import publish_event

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 10


def enqueue(
    db: Session,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    payload: dict,
) -> OutboxEvent:
    now = datetime.now(UTC)
    event = OutboxEvent(
        event_id=str(uuid4()),
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=payload,
        occurred_at=now,
        next_attempt_at=now,
    )
    db.add(event)
    logger.debug(
        "outbox_event_enqueued",
        extra={
            "event_id": event.event_id,
            "event_type": event_type,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
        },
    )
    return event


def drain_once(
    db: Session,
    publisher=publish_event,
    batch_size: int = 50,
    max_attempts: int = MAX_ATTEMPTS,
) -> int:
    """Publish one batch of pending events. Returns the number published.

    Rows are claimed with ``FOR UPDATE SKIP LOCKED`` so multiple publisher
    instances can run concurrently without sending the same row twice.
    """
    now = datetime.now(UTC)
    rows = db.scalars(
        select(OutboxEvent)
        .where(
            OutboxEvent.published_at.is_(None),
            OutboxEvent.failed_at.is_(None),
            OutboxEvent.next_attempt_at <= now,
        )
        .order_by(OutboxEvent.id)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()

    published = 0
    for row in rows:
        try:
            delivered = publisher(
                row.event_type,
                {**row.payload, "event_id": row.event_id},
            )
            if not delivered:
                raise RuntimeError(f"publisher rejected {row.event_type}")
        except Exception as exc:
            row.attempts += 1
            row.last_error = str(exc)[:1000]
            if row.attempts >= max_attempts:
                row.failed_at = now
                logger.error(
                    "Outbox event %s (%s) failed permanently after %s attempts",
                    row.event_id,
                    row.event_type,
                    row.attempts,
                )
                metrics.OUTBOX_EVENTS.labels(
                    event_type=row.event_type, result="failed"
                ).inc()
            else:
                delay = min(300, 2 ** min(row.attempts, 8)) + random.uniform(0, 1)
                row.next_attempt_at = now + timedelta(seconds=delay)
                logger.warning(
                    "Outbox event %s (%s) failed, retrying in %.1fs: %s",
                    row.event_id,
                    row.event_type,
                    delay,
                    exc,
                )
                metrics.OUTBOX_EVENTS.labels(
                    event_type=row.event_type, result="retry"
                ).inc()
        else:
            row.published_at = now
            row.last_error = None
            published += 1
            logger.debug(
                "outbox_event_published",
                extra={"event_id": row.event_id, "event_type": row.event_type},
            )
            metrics.OUTBOX_EVENTS.labels(
                event_type=row.event_type, result="published"
            ).inc()

    db.commit()
    return published
