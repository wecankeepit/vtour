"""Re:Earth keyless terrain heights, used to cross-check GraphHopper's SRTM heights
and to learn the local geoid undulation (Cesium and Google 3D Tiles use WGS84
ellipsoid heights; SRTM heights are above the EGM96 geoid).

Re-implemented from godseye server/providers/terrain.js: same upstream, small
chunks (the service answers at roughly 0.1 to 0.2 s per point), disk cache.
"""
from __future__ import annotations

from . import net

URL = "https://terrain.reearth.land/heights.json"
CHUNK = 32
# EGM96 undulation around Baltimore, used only when Re:Earth is unreachable.
FALLBACK_GEOID_M = -33.4


def heights(points: list[tuple[float, float]]) -> list[dict | None]:
    """points are (lat, lon). Each result: {elevation, geoid, ellipsoid} or None."""
    out: list[dict | None] = []
    for i in range(0, len(points), CHUNK):
        chunk = points[i:i + CHUNK]
        param = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in chunk)
        try:
            data = net.cached_json("terrain", URL, {"points": param}, timeout=40, max_age_days=365)
            res = data.get("results", [])
        except Exception:
            res = []
        for j in range(len(chunk)):
            r = res[j] if j < len(res) else None
            ok = isinstance(r, dict) and isinstance(r.get("ellipsoid"), (int, float))
            out.append(r if ok else None)
    return out
