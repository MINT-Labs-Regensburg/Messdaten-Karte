import math
import time
import uuid

from redis.asyncio import Redis

from app.errors import ApiError

PREFIX = "mk:rl:"

# Sliding Window als Sorted Set (Score = Zeitpunkt). Prüfen und Zählen laufen atomar in Redis,
# damit parallele Worker das Limit nicht gemeinsam überschreiten.
# ARGV: jetzt, Fenster (s), Limit (-1 = keins), "add" oder "check", eindeutiges Mitglied
# Rückgabe: {1, ""} erlaubt bzw. {0, ältester Zeitpunkt im Fenster}
_SCRIPT = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if limit >= 0 and redis.call('ZCARD', KEYS[1]) >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {0, oldest[2]}
end
if ARGV[4] == 'add' then
  redis.call('ZADD', KEYS[1], now, ARGV[5])
  redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
end
return {1, ''}
"""


class RateLimiter:
    """Sliding-Window-Limit in Redis, gemeinsam für alle Worker-Prozesse."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._script = redis.register_script(_SCRIPT)

    async def _run(self, key: str, limit: int, window: float, mode: str) -> None:
        now = time.time()
        allowed, oldest = await self._script(
            keys=[PREFIX + key], args=[now, window, limit, mode, uuid.uuid4().hex]
        )
        if not allowed:
            retry = max(1, math.ceil(float(oldest) + window - now))
            raise ApiError(
                429,
                "rate_limited",
                "Too many requests",
                headers={"Retry-After": str(retry)},
            )

    async def check(self, key: str, limit: int, window: float) -> None:
        """Wirft 429, wenn das Limit erreicht ist (zählt nicht mit)."""
        await self._run(key, limit, window, "check")

    async def add(self, key: str, window: float) -> None:
        await self._run(key, -1, window, "add")

    async def hit(self, key: str, limit: int, window: float) -> None:
        """Prüfen und zählen in einem Schritt (atomar)."""
        await self._run(key, limit, window, "add")

    async def reset(self, key: str) -> None:
        await self._redis.delete(PREFIX + key)
