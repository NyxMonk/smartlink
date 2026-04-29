"""
Cache utility — thin wrapper around Redis.
Graceful degradation: if Redis is not available, silently skip caching.
"""

import json
from app import redis_client


def cache_get(key: str) -> str | None:
    """Return cached value or None if miss/unavailable."""
    if redis_client is None:
        return None
    try:
        return redis_client.get(key)
    except Exception:
        return None


def cache_set(key: str, value: str, ttl: int = 300) -> bool:
    """Set a key with TTL in seconds. Returns True on success."""
    if redis_client is None:
        return False
    try:
        redis_client.setex(key, ttl, value)
        return True
    except Exception:
        return False


def cache_delete(key: str) -> bool:
    if redis_client is None:
        return False
    try:
        redis_client.delete(key)
        return True
    except Exception:
        return False


def cache_incr(key: str, ttl: int = 60) -> int | None:
    """
    Atomic increment — used for rate limiting counters.
    Returns new value or None if Redis unavailable.
    """
    if redis_client is None:
        return None
    try:
        val = redis_client.incr(key)
        if val == 1:
            redis_client.expire(key, ttl)
        return val
    except Exception:
        return None
