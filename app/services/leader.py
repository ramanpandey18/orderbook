"""Process-level single-writer lease.

The matching book is an in-memory, process-local structure, so only one API
instance may own it. A PostgreSQL session-level advisory lock enforces this.
This is a cooperative lease, not a fencing token: a paused old leader could
still believe it is the leader. Real deployments should pair this with a
monotonic fencing token on every write.
"""
import logging

from sqlalchemy import text

from app.db.session import engine

logger = logging.getLogger(__name__)

DEFAULT_LOCK_KEY = 0x45584348414E4745  # "EXCHANGE"


class SingleWriterLease:
    def __init__(self, key: int = DEFAULT_LOCK_KEY):
        self.key = key
        self._connection = None

    def acquire(self) -> bool:
        connection = engine.connect()
        acquired = bool(
            connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": self.key}
            ).scalar()
        )
        if not acquired:
            connection.close()
            logger.warning(
                "single_writer_lease_not_acquired", extra={"lock_key": self.key}
            )
            return False

        self._connection = connection
        logger.info("single_writer_lease_acquired", extra={"lock_key": self.key})
        return True

    def release(self) -> None:
        if self._connection is None:
            return
        try:
            self._connection.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": self.key}
            )
        finally:
            self._connection.close()
            self._connection = None
            logger.info(
                "single_writer_lease_released", extra={"lock_key": self.key}
            )
