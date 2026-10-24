import logging
import math
import threading
import time
from dataclasses import dataclass

from app.core import metrics
from app.core.config import settings

logger = logging.getLogger(__name__)

try:
    import redis
    from redis.exceptions import RedisError
except ImportError:
    redis = None
    class RedisError(Exception):
        pass


_LUA_TOKEN_BUCKET = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])

local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

local values = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(values[1])
local ts = tonumber(values[2])
if tokens == nil then
  tokens = burst
  ts = now
end

local elapsed = math.max(0, now - ts) / 1000
tokens = math.min(burst, tokens + elapsed * rate)

local allowed = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
end

redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', key, ttl)

local retry = 0
if allowed == 0 then
  retry = (cost - tokens) / rate
end

return {allowed, tostring(tokens), tostring(retry)}
"""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float

    def headers(self) -> dict[str, str]:
        headers = {
            "RateLimit-Limit": str(self.limit),
            "RateLimit-Remaining": str(self.remaining),
        }
        if not self.allowed:
            retry_after = str(max(1, math.ceil(self.retry_after)))
            headers["Retry-After"] = retry_after
            headers["RateLimit-Reset"] = retry_after
        return headers


class RateLimitExceeded(Exception):
    def __init__(self, decision: RateLimitDecision):
        self.decision = decision
        super().__init__("Rate limit exceeded")


_memory_lock = threading.Lock()
_memory_buckets: dict[str, tuple[float, float]] = {}
_redis_warned = False

_redis = None
if settings.rate_limit_backend in ("auto", "redis") and redis is not None:
    _redis = redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
    )


def _decision(
    allowed: bool, limit: int, tokens: float, retry_after: float
) -> RateLimitDecision:
    return RateLimitDecision(
        allowed=allowed,
        limit=limit,
        remaining=max(0, math.floor(tokens)),
        retry_after=max(0.0, retry_after),
    )


def _memory_check(
    key: str, rate: float, burst: int, cost: int
) -> RateLimitDecision:
    now = time.monotonic()
    with _memory_lock:
        tokens, last_seen = _memory_buckets.get(key, (float(burst), now))
        tokens = min(float(burst), tokens + max(0.0, now - last_seen) * rate)
        allowed = tokens >= cost
        if allowed:
            tokens -= cost
        _memory_buckets[key] = (tokens, now)
        if len(_memory_buckets) > 10_000:
            _prune_memory(now)
    retry_after = 0.0 if allowed else (cost - tokens) / rate
    return _decision(allowed, burst, tokens, retry_after)


def _prune_memory(now: float) -> None:
    stale = [key for key, (_, ts) in _memory_buckets.items() if now - ts > 600]
    for key in stale:
        _memory_buckets.pop(key, None)


def _redis_check(
    key: str, rate: float, burst: int, cost: int
) -> RateLimitDecision:
    ttl_ms = max(1000, int((burst / rate) * 2000) + 1000)
    raw = _redis.eval(
        _LUA_TOKEN_BUCKET,
        1,
        f"{settings.rate_limit_prefix}:{key}",
        rate,
        burst,
        cost,
        ttl_ms,
    )
    return _decision(
        allowed=bool(int(raw[0])),
        limit=burst,
        tokens=float(raw[1]),
        retry_after=float(raw[2]),
    )


def _record(key: str, decision: RateLimitDecision, backend: str) -> None:
    metrics.RATE_LIMIT_DECISIONS.labels(
        scope=key.split(":", 1)[0],
        decision="allowed" if decision.allowed else "denied",
        backend=backend,
    ).inc()


def check(key: str, rate: float, burst: int, cost: int = 1) -> RateLimitDecision:
    global _redis_warned

    if not settings.rate_limit_enabled:
        decision = _decision(True, burst, float(burst), 0.0)
        _record(key, decision, "disabled")
        return decision

    rate = max(rate, 0.001)
    burst = max(int(burst), cost)

    if _redis is None or settings.rate_limit_backend == "memory":
        decision = _memory_check(key, rate, burst, cost)
        _record(key, decision, "memory")
        return decision

    try:
        decision = _redis_check(key, rate, burst, cost)
        _record(key, decision, "redis")
        return decision
    except (RedisError, OSError) as exc:
        if not _redis_warned:
            logger.warning(
                "Rate limit Redis unavailable; using in-process fallback: %s", exc
            )
            _redis_warned = True
        decision = _memory_check(key, rate, burst, cost)
        _record(key, decision, "memory_fallback")
        return decision


def enforce(key: str, rate: float, burst: int, cost: int = 1) -> None:
    decision = check(key, rate, burst, cost)
    if not decision.allowed:
        raise RateLimitExceeded(decision)


def reset_rate_limits() -> None:
    with _memory_lock:
        _memory_buckets.clear()
    if _redis is not None:
        try:
            for key in _redis.scan_iter(
                match=f"{settings.rate_limit_prefix}:*", count=500
            ):
                _redis.delete(key)
        except (RedisError, OSError):
            logger.warning("Could not clear Redis rate limit keys", exc_info=True)
