"""Application logging configuration.

Uses the standard library ``logging`` module with ``basicConfig`` so every
record is written to stdout/stream and therefore appears in ``docker logs``.
Set ``LOG_LEVEL`` to control verbosity (DEBUG, INFO, WARNING, ERROR, CRITICAL)
and ``LOG_JSON=true`` for machine-readable output.
"""
import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

from app.core.config import settings

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

DEFAULT_LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | %(name)s | "
    "request_id=%(request_id)s | %(message)s"
)
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_STANDARD_ATTRS = set(
    logging.LogRecord(
        name="", level=0, pathname="", lineno=0, msg="", args=(), exc_info=None
    ).__dict__
) | {"message", "asctime", "request_id"}


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _configure_uvicorn(logger_name: str, level: int) -> None:
    """Route uvicorn loggers through the root handler for a single format."""
    uvicorn_logger = logging.getLogger(logger_name)
    uvicorn_logger.handlers.clear()
    uvicorn_logger.propagate = True
    uvicorn_logger.setLevel(level)


def configure_logging() -> None:
    root = logging.getLogger()
    if any(getattr(handler, "_exchange_handler", False) for handler in root.handlers):
        return

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    log_format = settings.log_format or DEFAULT_LOG_FORMAT

    logging.basicConfig(
        level=level,
        format=log_format,
        datefmt=DATE_FORMAT,
        stream=sys.stdout,
        force=True,
    )

    for handler in root.handlers:
        handler._exchange_handler = True
        handler.addFilter(RequestIdFilter())
        if settings.log_json:
            handler.setFormatter(JsonFormatter())

    logging.getLogger("uvicorn").setLevel(level)
    _configure_uvicorn("uvicorn.error", level)
    _configure_uvicorn("uvicorn.access", logging.WARNING)
    logging.getLogger("pika").setLevel(logging.WARNING)

    root.info(
        "logging_configured",
        extra={"log_level": settings.log_level.upper(), "log_json": settings.log_json},
    )


def set_request_id(request_id: str) -> None:
    request_id_ctx.set(request_id)


def reset_request_id(token) -> None:
    request_id_ctx.reset(token)
