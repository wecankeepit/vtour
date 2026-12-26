"""Geometry helpers: a local metric projection, bearings, and polyline resampling."""
from __future__ import annotations

import math
import os
from functools import lru_cache

import numpy as np
from pyproj import Transformer

EARTH_R = 6371008.8
# UTM zone 18N covers Baltimore, where the engine plans. A Rail elsewhere (the Hyperlapse.js
# exemplars) records its own zone as `metricCrs`, and every command on it runs with
# JE_METRIC_CRS set to that zone (EPSG:326ZZ, northern UTM zones).
METRIC_CRS = os.environ.get("JE_METRIC_CRS") or "EPSG:32618"
UTM_CENTRAL_MERIDIAN = -183.0 + 6.0 * int(METRIC_CRS.split(":")[1][-2:])


@lru_cache(maxsize=1)
def _fwd():
    return Transformer.from_crs("EPSG:4326", METRIC_CRS, always_xy=True)


@lru_cache(maxsize=1)
def _inv():
    return Transformer.from_crs(METRIC_CRS, "EPSG:4326", always_xy=True)


def to_metric(lon, lat):
    """lon/lat (scalars or arrays) -> x/y metres in METRIC_CRS."""
    return _fwd().transform(lon, lat)


def to_lonlat(x, y):
    return _inv().transform(x, y)


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2) -> float:
    """Initial forward bearing, 0 = north, clockwise."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def resample(coords: list[list[float]], spacing_m: float) -> dict[str, np.ndarray]:
    """Resample a [lon, lat, ele] polyline every `spacing_m` metres along its length.

    Distances are measured in the metric projection; position and elevation are
    linearly interpolated inside the bracketing segment. The true end point is
    always the last sample. Zero-length segments are dropped first.
    """
    arr = np.asarray(coords, dtype=float)
    if arr.shape[1] < 3:
        arr = np.column_stack([arr, np.full(len(arr), np.nan)])
    x, y = (np.asarray(v) for v in to_metric(arr[:, 0], arr[:, 1]))
    seg = np.hypot(np.diff(x), np.diff(y))
    keep = np.concatenate([[True], seg > 0.01])
    arr, x, y = arr[keep], x[keep], y[keep]
    seg = np.hypot(np.diff(x), np.diff(y))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    s = np.arange(0.0, total, spacing_m)
    if total - s[-1] > 1e-6:
        s = np.append(s, total)
    sx, sy = np.interp(s, cum, x), np.interp(s, cum, y)
    ele = np.interp(s, cum, arr[:, 2])
    lon, lat = (np.asarray(v) for v in to_lonlat(sx, sy))
    return {"s": s, "x": sx, "y": sy, "lon": lon, "lat": lat, "ele": ele}


def headings(x: np.ndarray, y: np.ndarray, s: np.ndarray, window_m: float) -> np.ndarray:
    """Heading per sample: bearing to the next sample, then a circular low-pass
    (mean of unit vectors) over `window_m` of track centred on the sample.

    Bearings are measured on the UTM grid and corrected to true north by the
    meridian convergence (about 1.1 degrees at Baltimore).
    """
    raw = np.arctan2(np.diff(x), np.diff(y))  # radians from grid north, clockwise
    raw = np.append(raw, raw[-1])
    ux, uy = np.sin(raw), np.cos(raw)
    half = window_m / 2.0
    lo = np.searchsorted(s, s - half, side="left")
    hi = np.searchsorted(s, s + half, side="right")
    cx = np.concatenate([[0.0], np.cumsum(ux)])
    cy = np.concatenate([[0.0], np.cumsum(uy)])
    grid = np.degrees(np.arctan2(cx[hi] - cx[lo], cy[hi] - cy[lo]))
    return (grid + convergence_deg(x, y)) % 360.0


def convergence_deg(x, y):
    """Grid-to-true correction: true bearing = grid bearing + convergence."""
    lon, lat = (np.asarray(v) for v in to_lonlat(x, y))
    return np.degrees(np.arctan(np.tan(np.radians(lon - UTM_CENTRAL_MERIDIAN)) * np.sin(np.radians(lat))))
