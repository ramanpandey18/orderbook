"""Standalone outbox publisher.

Run with: ``python -m app.workers.outbox_publisher``.
Keeping this outside the API process means broker latency or a worker crash
never blocks order placement.
"""
import logging
import signal
import time

from app.core.config import settings
from app.db.session import SessionLocal
from app.services.outbox import drain_once

logger = logging.getLogger(__name__)

_stopping = False


def _handle_signal(signum, frame) -> None:
    global _stopping
    _stopping = True
    logger.info("Outbox publisher stopping (signal %s)", signum)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info("Outbox publisher started")
    while not _stopping:
        published = 0
        try:
            with SessionLocal() as db:
                published = drain_once(
                    db,
                    batch_size=settings.outbox_batch_size,
                    max_attempts=settings.outbox_max_attempts,
                )
        except Exception:
            logger.exception("Outbox drain failed")
        if published == 0:
            time.sleep(settings.outbox_poll_seconds)
    logger.info("Outbox publisher stopped")


if __name__ == "__main__":
    main()
