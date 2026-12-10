"""Redis cache and RabbitMQ event publisher integrations.

The database remains authoritative. Orders enqueue events in the transactional
outbox; the dedicated publisher worker calls ``publish_event``. A broker outage
therefore delays delivery instead of rolling back a committed order. Delivery is
at-least-once and consumers deduplicate on ``event_id``.
"""

import json
import logging
from typing import Any

try:
    import pika
except ImportError:  # Allows API/unit tests without broker extra installed.
    pika = None
try:
    import redis
    from redis.exceptions import RedisError
except ImportError:  # Allows tests to run before optional infra dependencies are installed.
    redis = None

    class RedisError(Exception):
        pass


from app.core.config import settings

logger = logging.getLogger(__name__)

_redis = (
    redis.Redis.from_url(
        settings.redis_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1
    )
    if redis is not None
    else None
)


def redis_ping() -> bool:
    if _redis is None:
        return False
    try:
        return bool(_redis.ping())
    except RedisError:
        return False


def cache_get(key: str) -> Any | None:
    if _redis is None:
        return None
    try:
        value = _redis.get(key)
        if value:
            logger.debug("cache_hit", extra={"cache_key": key})
            return json.loads(value)
        logger.debug("cache_miss", extra={"cache_key": key})
        return None
    except (RedisError, ValueError):
        logger.warning("Redis cache read failed", extra={"cache_key": key}, exc_info=True)
        return None


def cache_set(key: str, value: Any, ttl: int = 3) -> None:
    if _redis is None:
        return
    try:
        _redis.setex(key, ttl, json.dumps(value, default=str))
        logger.debug("cache_write", extra={"cache_key": key, "ttl": ttl})
    except RedisError:
        logger.warning("Redis cache write failed", exc_info=True)


def invalidate_market_cache(market_id: int) -> None:
    if _redis is None:
        return
    try:
        _redis.delete(f"market:{market_id}:depth", f"market:{market_id}:trades")
        logger.debug("cache_invalidated", extra={"market_id": market_id})
    except RedisError:
        logger.warning("Redis cache invalidation failed", exc_info=True)


def rabbitmq_ping() -> bool:
    if pika is None:
        return False
    connection = None
    try:
        credentials = pika.PlainCredentials(settings.rabbitmq_user, settings.rabbitmq_password)
        params = pika.ConnectionParameters(
            host=settings.rabbitmq_host,
            port=settings.rabbitmq_port,
            credentials=credentials,
            heartbeat=5,
            socket_timeout=1,
            blocked_connection_timeout=1,
            connection_attempts=1,
        )
        connection = pika.BlockingConnection(params)
        return bool(connection.is_open)
    except Exception:
        return False
    finally:
        if connection is not None and connection.is_open:
            connection.close()


def publish_event(event_type: str, payload: dict) -> bool:
    """Publish a durable RabbitMQ event. Returns False when broker is unavailable."""
    if pika is None:
        logger.warning("pika is not installed; skipping RabbitMQ publish")
        return False
    connection = None
    try:
        credentials = pika.PlainCredentials(settings.rabbitmq_user, settings.rabbitmq_password)
        params = pika.ConnectionParameters(
            host=settings.rabbitmq_host,
            port=settings.rabbitmq_port,
            credentials=credentials,
            heartbeat=10,
            blocked_connection_timeout=2,
            socket_timeout=2,
            connection_attempts=1,
        )
        connection = pika.BlockingConnection(params)
        channel = connection.channel()
        channel.exchange_declare(exchange="exchange.events", exchange_type="topic", durable=True)
        channel.queue_declare(queue="exchange.events", durable=True)
        channel.queue_bind(queue="exchange.events", exchange="exchange.events", routing_key="#")
        channel.confirm_delivery()
        message = {"event_type": event_type, "payload": payload}
        # basic_publish raises NackError/UnroutableError on failure when confirms
        # are enabled; otherwise it returns None, so do not use its return value.
        channel.basic_publish(
            exchange="exchange.events",
            routing_key=event_type.lower(),
            body=json.dumps(message, default=str),
            properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"),
            mandatory=True,
        )
        logger.debug("rabbitmq_event_published", extra={"event_type": event_type})
        return True
    except Exception:
        logger.warning("RabbitMQ publish failed for %s", event_type, exc_info=True)
        return False
    finally:
        if connection is not None and connection.is_open:
            connection.close()
