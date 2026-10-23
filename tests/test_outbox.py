from datetime import UTC, datetime

from sqlalchemy import func, select

from app.domain.models import OutboxEvent
from app.services import outbox


def test_rollback_discards_outbox_event(db):
    outbox.enqueue(db, "OrderPlaced", "order", "1", {"order_id": 1})
    db.rollback()

    assert db.scalar(select(func.count(OutboxEvent.id))) == 0


def test_drain_publishes_then_retries_failures(db):
    outbox.enqueue(db, "OrderPlaced", "order", "1", {"order_id": 1})
    db.commit()

    sent = []

    def ok_publisher(event_type, payload):
        sent.append((event_type, payload))
        return True

    assert outbox.drain_once(db, publisher=ok_publisher) == 1
    assert sent[0][0] == "OrderPlaced"
    assert sent[0][1]["event_id"]
    assert all(
        event.published_at is not None
        for event in db.scalars(select(OutboxEvent)).all()
    )

    broken = outbox.enqueue(db, "Broken", "order", "2", {"order_id": 2})
    db.commit()

    def failing_publisher(event_type, payload):
        return False

    assert outbox.drain_once(db, publisher=failing_publisher) == 0
    db.refresh(broken)
    assert broken.attempts == 1
    assert broken.published_at is None
    assert broken.failed_at is None
    assert "rejected" in broken.last_error
    assert broken.next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC)


def test_retries_stop_after_max_attempts(db):
    event = outbox.enqueue(db, "Broken", "order", "3", {"order_id": 3})
    db.commit()

    def failing_publisher(event_type, payload):
        return False

    for _ in range(2):
        db.execute(
            OutboxEvent.__table__.update()
            .where(OutboxEvent.id == event.id)
            .values(next_attempt_at=datetime.now(UTC))
        )
        db.commit()
        outbox.drain_once(db, publisher=failing_publisher, max_attempts=2)

    db.refresh(event)
    assert event.attempts == 2
    assert event.failed_at is not None
