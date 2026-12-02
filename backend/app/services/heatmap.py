"""Interpolation der Messpunkte auf ein Gitter im Projektkreis (Kriging, IDW-Fallback)."""

import asyncio
import contextlib
import hashlib
import json
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np
from redis.asyncio import Redis
from redis.asyncio.lock import Lock
from redis.exceptions import RedisError

from app.services.geo import circle_bounds, to_local_xy

# Aggregation bei vielen Punkten: so viele Zellen entlang des Durchmessers
AGG_CELLS_ACROSS = 30
CHUNK = 2000


@dataclass(frozen=True)
class GridSpec:
    center_lat: float
    center_lon: float
    radius_m: float
    resolution: int
    vmin: float | None  # None = Farbskala aus den Daten
    vmax: float | None
    min_points: int
    max_points: int


def _aggregate(xy: np.ndarray, z: np.ndarray, cell: float) -> tuple[np.ndarray, np.ndarray]:
    """Mittelt Punkte, die in dieselbe Rasterzelle (Kantenlänge `cell` m) fallen."""
    keys = np.floor(xy / cell).astype(np.int64)
    uniq, inverse = np.unique(keys, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1)
    counts = np.bincount(inverse).astype(float)
    mx = np.bincount(inverse, weights=xy[:, 0]) / counts
    my = np.bincount(inverse, weights=xy[:, 1]) / counts
    mz = np.bincount(inverse, weights=z) / counts
    return np.column_stack([mx, my]), mz


def _idw(xy: np.ndarray, z: np.ndarray, gx: np.ndarray, gy: np.ndarray) -> np.ndarray:
    out = np.empty(len(gx))
    for start in range(0, len(gx), CHUNK):
        sx, sy = gx[start : start + CHUNK], gy[start : start + CHUNK]
        d2 = (sx[:, None] - xy[None, :, 0]) ** 2 + (sy[:, None] - xy[None, :, 1]) ** 2
        w = 1.0 / np.maximum(d2, 1e-6)
        out[start : start + CHUNK] = (w * z[None, :]).sum(axis=1) / w.sum(axis=1)
    return out


# Ab so vielen Punkten wird das Variogramm aus den Daten angepasst (sonst aus der Punktverteilung)
AUTO_FIT_MIN_POINTS = 15
# Eine angepasste Reichweite unter diesem Anteil der gewünschten Reichweite wäre zu kurz
MIN_RANGE_FRACTION = 0.35


def _kriging(
    xy: np.ndarray, z: np.ndarray, gx: np.ndarray, gy: np.ndarray, radius_m: float
) -> tuple[np.ndarray, np.ndarray]:
    """Ordinary Kriging, dessen Punkte sich über das ganze Gebiet gegenseitig beeinflussen.

    Ein frei angepasstes Variogramm hat bei wenigen Punkten oft eine Reichweite kleiner als der
    Punktabstand; dann sagt das Kriging abseits der Punkte überall den Mittelwert voraus (eine
    „Standardfläche“ mit Flecken um die Messpunkte). Deshalb reicht der Einfluss der Punkte
    mindestens über das ganze Gebiet (Reichweite ≥ Kreisdurchmesser; Sill = Streuung der Werte,
    nahezu kein Nugget). Die Datenanpassung wird nur genutzt, wenn genug Punkte da sind und sie
    eine ebenso weite Reichweite liefert.
    """
    from pykrige.ok import OrdinaryKriging
    from scipy.spatial.distance import pdist

    def build(params: dict[str, float] | None) -> OrdinaryKriging:
        return OrdinaryKriging(
            xy[:, 0],
            xy[:, 1],
            z,
            variogram_model="spherical",
            variogram_parameters=params,
            verbose=False,
            enable_plotting=False,
            coordinates_type="euclidean",
        )

    reach = max(float(pdist(xy).max()), 2 * radius_m)
    sill = float(np.var(z))
    ok = None
    if len(z) >= AUTO_FIT_MIN_POINTS:
        fitted = build(None)
        if fitted.variogram_model_parameters[1] >= MIN_RANGE_FRACTION * reach:
            ok = fitted
    if ok is None:
        ok = build({"sill": sill, "range": reach, "nugget": 0.001 * sill})
    vals = np.empty(len(gx))
    var = np.empty(len(gx))
    for start in range(0, len(gx), CHUNK):
        v, s = ok.execute("points", gx[start : start + CHUNK], gy[start : start + CHUNK])
        vals[start : start + CHUNK] = np.ma.filled(v, np.nan)
        var[start : start + CHUNK] = np.ma.filled(s, np.nan)
    return vals, var


def compute_grid(points: list[tuple[float, float, float]], spec: GridSpec) -> dict[str, Any]:
    """`points` = (lat, lon, value). Blockierend (CPU) – mit `asyncio.to_thread` aufrufen."""
    base: dict[str, Any] = {"point_count": 0}
    data_min = data_max = 0.0
    if points:
        arr = np.array(
            [
                (*to_local_xy(lat, lon, spec.center_lat, spec.center_lon), v)
                for lat, lon, v in points
            ]
        )
        data_min, data_max = float(arr[:, 2].min()), float(arr[:, 2].max())
        # Gleiche Orte (auf 1 m gerundet) mitteln
        xy, z = _aggregate(arr[:, :2], arr[:, 2], 1.0)
        if len(z) > spec.max_points:
            xy, z = _aggregate(xy, z, 2 * spec.radius_m / AGG_CELLS_ACROSS)
        base["point_count"] = len(z)
    else:
        xy, z = np.empty((0, 2)), np.empty(0)

    if len(z) < spec.min_points:
        return {**base, "status": "insufficient_data"}

    n = spec.resolution
    cell = 2 * spec.radius_m / n
    cols = -spec.radius_m + (np.arange(n) + 0.5) * cell
    rows = spec.radius_m - (np.arange(n) + 0.5) * cell  # Nord → Süd
    gx_full, gy_full = np.meshgrid(cols, rows)
    inside = gx_full**2 + gy_full**2 <= spec.radius_m**2
    gx, gy = gx_full[inside], gy_full[inside]

    variance: np.ndarray | None
    if float(np.ptp(z)) == 0.0:
        # Konstante Werte: Kriging ist nicht definiert
        values = np.full(len(gx), float(z[0]))
        variance = np.zeros(len(gx))
        method = "idw_fallback"
    else:
        try:
            values, variance = _kriging(xy, z, gx, gy, spec.radius_m)
            if not (np.isfinite(values).all() and np.isfinite(variance).all()):
                raise ValueError("non-finite kriging result")
            method = "kriging"
        except Exception:  # Singuläre Matrix, Variogramm-Fit schlägt fehl, ...
            values, variance, method = _idw(xy, z, gx, gy), None, "idw_fallback"

    # Farbskala: feste Grenzen der Messgröße oder dynamisch aus den vorhandenen Daten.
    # Die Interpolation wird auf diesen Bereich beschnitten (Legende und Farben passen so zusammen).
    if spec.vmin is not None and spec.vmax is not None:
        low, high = spec.vmin, spec.vmax
    else:
        low, high = data_min, data_max
    values = np.clip(values, low, high)

    def to_grid(flat: np.ndarray) -> list[list[float | None]]:
        full = np.full((n, n), np.nan)
        full[inside] = flat
        return [
            [None if math.isnan(x) else round(float(x), 4) for x in row] for row in full.tolist()
        ]

    grid: dict[str, Any] = {"rows": n, "cols": n, "values": to_grid(values)}
    if variance is not None:
        grid["variance"] = to_grid(np.maximum(variance, 0.0))
    return {
        **base,
        "status": "ok",
        "method": method,
        "bounds": circle_bounds(spec.center_lat, spec.center_lon, spec.radius_m),
        "grid": grid,
        "value_range": {"min": low, "max": high},
    }


CacheKey = tuple[Any, ...]
CACHE_PREFIX = "mk:hm:"
POLL_S = 0.1


class HeatmapCache:
    """Gemeinsamer Cache aller Worker in Redis, mit Entprellung.

    Nach Änderungen wird höchstens alle `min_interval` s neu gerechnet. Pro Schlüssel rechnet
    immer nur ein Worker (Redis-Sperre); die anderen warten auf sein Ergebnis. Einträge laufen
    nach `ttl` s ab.
    """

    def __init__(self, redis: Redis, ttl: int, min_interval: float):
        self._redis = redis
        self._ttl = ttl
        self._min_interval = min_interval
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}

    @staticmethod
    def _version_key(project_id: uuid.UUID) -> str:
        return f"{CACHE_PREFIX}ver:{project_id}"

    @staticmethod
    def _entry_key(project_id: uuid.UUID, key: CacheKey) -> str:
        digest = hashlib.sha256(repr(key).encode()).hexdigest()
        return f"{CACHE_PREFIX}entry:{project_id}:{digest}"

    async def invalidate(self, project_id: uuid.UUID) -> None:
        await self._redis.incr(self._version_key(project_id))

    async def drop_project(self, project_id: uuid.UUID) -> None:
        pattern = f"{CACHE_PREFIX}entry:{project_id}:*"
        entries = [k async for k in self._redis.scan_iter(match=pattern)]
        await self._redis.delete(self._version_key(project_id), *entries)

    async def get(
        self,
        project_id: uuid.UUID,
        key: CacheKey,
        compute: Callable[[], Awaitable[dict[str, Any]]],
        timeout: float,
    ) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(self._get(project_id, key, compute, timeout), timeout)
        except Exception:  # Timeout, Fehler in der Berechnung oder Redis nicht erreichbar
            return {"status": "failed", "point_count": 0}

    async def _get(
        self,
        project_id: uuid.UUID,
        key: CacheKey,
        compute: Callable[[], Awaitable[dict[str, Any]]],
        timeout: float,
    ) -> dict[str, Any]:
        entry_key = self._entry_key(project_id, key)
        while True:
            raw_version, raw_entry = await self._redis.mget(
                self._version_key(project_id), entry_key
            )
            version = int(raw_version or 0)
            if raw_entry is not None:
                entry = json.loads(raw_entry)
                fresh = entry["version"] == version
                if fresh or time.time() - entry["at"] < self._min_interval:
                    return entry["result"]

            task = self._inflight.get(entry_key)
            if task is None:
                # Die Sperre überdauert den Timeout: die Berechnung läuft danach weiter und
                # füllt den Cache für spätere Anfragen.
                lock = self._redis.lock(
                    entry_key + ":lock", timeout=2 * timeout, raise_on_release_error=False
                )
                if await lock.acquire(blocking=False):
                    task = asyncio.create_task(self._run(entry_key, lock, version, compute))
                    self._inflight[entry_key] = task
                    task.add_done_callback(lambda _t, k=entry_key: self._inflight.pop(k, None))
            if task is not None:
                return await asyncio.shield(task)
            await asyncio.sleep(POLL_S)  # ein anderer Worker rechnet gerade

    async def _run(
        self,
        entry_key: str,
        lock: Lock,
        version: int,
        compute: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        try:
            result = await compute()
            result["computed_at"] = datetime.now(UTC).isoformat()
            entry = {"version": version, "at": time.time(), "result": result}
            await self._redis.set(entry_key, json.dumps(entry), ex=self._ttl)
            return result
        finally:
            with contextlib.suppress(RedisError):
                await lock.release()
