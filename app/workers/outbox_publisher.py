"""Standalone outbox publisher.

Run with: ``python -m app.workers.outbox_publisher``.
Keeping this outside the API process means broker latency or a worker crash
never blocks order placement.
"""
import logging
import signal
import time

from prometheus_client import start_http_server

from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.services.outbox import drain_once

logger = logging.getLogger(__name__)

_stopping = False


def _handle_signal(signum, frame) -> None:
    global _stopping
    _stopping = True
    logger.info("Outbox publisher stopping (signal %s)", signum)


def main() -> None:
    configure_logging()
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if settings.worker_metrics_port > 0:
        start_http_server(settings.worker_metrics_port)
        logger.info(
            "Worker metrics listening",
            extra={"metrics_port": settings.worker_metrics_port},
        )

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
        if published:
            logger.info("Outbox batch published", extra={"published": published})
        else:
            logger.debug("Outbox batch empty; sleeping")
            time.sleep(settings.outbox_poll_seconds)
    logger.info("Outbox publisher stopped")


if __name__ == "__main__":
    main()
