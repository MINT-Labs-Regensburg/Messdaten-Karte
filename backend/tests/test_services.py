import asyncio

import pytest
from redis.asyncio import Redis as AsyncRedis

from app.errors import ApiError
from app.services.geo import circle_bounds, from_local_xy, haversine_m, in_circle, to_local_xy
from app.services.ratelimit import PREFIX, RateLimiter
from tests.conftest import TEST_REDIS_URL


def test_haversine_known_distance():
    # 0,001° Breitengrad ≈ 111,2 m
    assert haversine_m(49.0, 12.0, 49.001, 12.0) == pytest.approx(111.19, abs=0.1)
    assert haversine_m(49.0, 12.0, 49.0, 12.0) == 0


def test_circle_boundary_is_inclusive():
    lat, lon = 49.0, 12.0
    d = haversine_m(lat, lon, lat + 0.003, lon)
    assert in_circle(lat + 0.003, lon, lat, lon, d)
    assert not in_circle(lat + 0.003, lon, lat, lon, d - 0.01)


def test_local_projection_roundtrip():
    x, y = to_local_xy(49.003, 12.004, 49.0, 12.0)
    lat, lon = from_local_xy(x, y, 49.0, 12.0)
    assert (lat, lon) == pytest.approx((49.003, 12.004))
    bounds = circle_bounds(49.0, 12.0, 500)
    assert bounds["south"] < 49.0 < bounds["north"] and bounds["west"] < 12.0 < bounds["east"]
    assert haversine_m(49.0, 12.0, bounds["north"], 12.0) == pytest.approx(500, abs=1)


# ------------------------------------------------------------------ Rate-Limiter (Redis)


@pytest.mark.anyio
async def test_rate_limiter_window(aredis, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("app.services.ratelimit.time.time", lambda: clock[0])
    limiter = RateLimiter(aredis)
    await limiter.hit("k", 2, 60)
    await limiter.hit("k", 2, 60)
    with pytest.raises(ApiError) as exc:
        await limiter.hit("k", 2, 60)
    assert exc.value.status_code == 429 and int(exc.value.headers["Retry-After"]) == 60
    await limiter.hit("other", 2, 60)  # eigener Schlüssel
    clock[0] += 61
    await limiter.hit("k", 2, 60)  # Fenster abgelaufen


@pytest.mark.anyio
async def test_rate_limiter_check_does_not_count_and_reset_clears(aredis):
    limiter = RateLimiter(aredis)
    for _ in range(5):
        await limiter.check("k", 1, 60)
    await limiter.add("k", 60)
    with pytest.raises(ApiError):
        await limiter.check("k", 1, 60)
    await limiter.reset("k")
    await limiter.check("k", 1, 60)


@pytest.mark.anyio
async def test_rate_limiter_is_shared_between_workers(aredis):
    """Zwei Instanzen mit eigenen Verbindungen stehen für zwei Worker-Prozesse."""
    other = AsyncRedis.from_url(TEST_REDIS_URL)
    try:
        a, b = RateLimiter(aredis), RateLimiter(other)
        await a.hit("k", 2, 60)
        await b.hit("k", 2, 60)
        with pytest.raises(ApiError):
            await a.hit("k", 2, 60)
        await b.reset("k")
        await a.hit("k", 2, 60)
    finally:
        await other.aclose()


@pytest.mark.anyio
async def test_rate_limiter_hit_is_atomic_under_concurrency(aredis):
    limiter = RateLimiter(aredis)
    results = await asyncio.gather(
        *(limiter.hit("k", 5, 60) for _ in range(20)), return_exceptions=True
    )
    assert sum(r is None for r in results) == 5
    assert all(isinstance(r, ApiError) for r in results if r is not None)


@pytest.mark.anyio
async def test_rate_limiter_keys_expire_with_the_window(aredis):
    limiter = RateLimiter(aredis)
    await limiter.add("k", 60)
    assert 0 < await aredis.pttl(PREFIX + "k") <= 60_000
