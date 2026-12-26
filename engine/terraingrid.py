"""The web package's terrain grid (2026-11-22): Re:Earth ground round the route, for the player's ground beam (worker1:
wedges off the road) and anything else that stands on the ground.

    data/web/<slug>/terrain/ground.json  its header (manifest.terrain's copy, for a manifest written later)
    data/web/<slug>/terrain/ground.bin   int16 little endian, row-major, row 0 the south edge, column 0 the west edge:
                                         height = offsetM + value * scaleM (WGS84 ellipsoid metres, drone/track.json's
                                         datum); NODATA outside the corridor
    manifest.terrain = {file, format, w, h, lat0, lon0, dLat, dLon, stepM, scaleM, offsetM, nodata, datum, corridorM}

The grid is regular in latitude and longitude (lat0, lon0: the south-west cell's centre; dLat, dLon: about STEP_M
at the route's mean latitude), so the player needs no projection: col = (lon - lon0) / dLon, row = (lat - lat0) /
dLat, bilinear. Only cells within CORRIDOR_M of the route (plus a cell) are asked of Re:Earth (free, keyless,
cached per request); the raw heights are kept in the journey folder (terrain-<step>m-<corridor>m.npz) so a re-export
asks nothing.

    python -m engine.terraingrid <slug> [--data <data dir>]
"""
from __future__ import annotations

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
STEP_M = 25.0
CORRIDOR_M = 1000.0
MAX_CELLS = 120_000  # a longer route's corridor takes coarser cells (a 180 km ride: about 55 m; Re:Earth answers
#                      about 25 cells a second, so this is at most about 40 min, once)
SCALE_M = 0.1
NODATA = -32768
R = 6371008.8
FILE = "terrain/ground.bin"


def log(m: str) -> None:
    print(f"[terrain] {m}", flush=True)


def grid_spec(samples: list[dict], step_m: float = STEP_M, corridor_m: float = CORRIDOR_M) -> dict:
    """The lat/lon grid over the route's box padded by the corridor (and a cell)."""
    lat = [p["lat"] for p in samples]
    lon = [p["lon"] for p in samples]
    length = float(samples[-1].get("s") or 0.0)
    cells = (2 * corridor_m * length + math.pi * corridor_m ** 2) / step_m ** 2
    if cells > MAX_CELLS:
        step_m = math.ceil(step_m * math.sqrt(cells / MAX_CELLS))
    mlat = (min(lat) + max(lat)) / 2
    dlat = math.degrees(step_m / R)
    dlon = math.degrees(step_m / (R * math.cos(math.radians(mlat))))
    pad_lat = math.degrees((corridor_m + step_m) / R)
    pad_lon = pad_lat / math.cos(math.radians(mlat))
    lat0 = math.floor((min(lat) - pad_lat) / dlat) * dlat
    lon0 = math.floor((min(lon) - pad_lon) / dlon) * dlon
    h = int(math.ceil((max(lat) + pad_lat - lat0) / dlat)) + 1
    w = int(math.ceil((max(lon) + pad_lon - lon0) / dlon)) + 1
    return {"lat0": lat0, "lon0": lon0, "dLat": dlat, "dLon": dlon, "w": w, "h": h, "stepM": step_m,
            "corridorM": corridor_m}


def corridor_mask(samples: list[dict], spec: dict) -> np.ndarray:
    """(h, w) True for the cells within the corridor (plus one cell) of the route."""
    from shapely import points as shp_points
    from shapely.geometry import LineString
    mlat = spec["lat0"] + spec["dLat"] * spec["h"] / 2
    k = math.cos(math.radians(mlat))

    def xy(la, lo):
        return np.radians(np.asarray(lo) - spec["lon0"]) * R * k, np.radians(np.asarray(la) - spec["lat0"]) * R
    rx, ry = xy([p["lat"] for p in samples], [p["lon"] for p in samples])
    area = LineString(np.c_[rx, ry]).buffer(spec["corridorM"] + spec["stepM"])
    rows, cols = np.mgrid[0:spec["h"], 0:spec["w"]]
    gx, gy = xy(spec["lat0"] + rows * spec["dLat"], spec["lon0"] + cols * spec["dLon"])
    return area.contains(shp_points(gx.ravel(), gy.ravel())).reshape(spec["h"], spec["w"])


def fetch(samples: list[dict], spec: dict, cache: Path, threads: int = 2) -> np.ndarray:
    """(h, w) Re:Earth ellipsoid heights, NaN outside the corridor or where Re:Earth gives none; cached at `cache`."""
    if cache.exists():
        d = np.load(cache)
        if all(abs(float(d[k]) - spec[k]) < 1e-12 for k in ("lat0", "lon0", "dLat", "dLon")) and d["z"].shape == (spec["h"], spec["w"]):
            return d["z"]
    from . import terrain
    mask = corridor_mask(samples, spec)
    rr, cc = np.nonzero(mask)
    pts = [(spec["lat0"] + r * spec["dLat"], spec["lon0"] + c * spec["dLon"]) for r, c in zip(rr, cc)]
    log(f"{len(pts)} cells from Re:Earth ({spec['w']}x{spec['h']} grid, {spec['stepM']:g} m)")
    t0 = time.time()
    chunks = [pts[i:i + 256] for i in range(0, len(pts), 256)]
    with ThreadPoolExecutor(threads) as ex:
        res = [h for part in ex.map(terrain.heights, chunks) for h in part]
    z = np.full((spec["h"], spec["w"]), np.nan)
    z[rr, cc] = [sea_level(h) for h in res]
    log(f"{int(np.isfinite(z).sum())} heights in {time.time() - t0:.0f}s")
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, z=z, **{k: spec[k] for k in ("lat0", "lon0", "dLat", "dLon")})
    tmp.replace(cache)
    return z


def sea_level(h: dict | None) -> float:
    """A cell's ellipsoid height, the sea at its surface (the geoid there: worker1's beam lies on the water), never
    a sea floor."""
    if not h:
        return np.nan
    if isinstance(h.get("elevation"), (int, float)) and isinstance(h.get("geoid"), (int, float)):
        return float(h["geoid"]) + max(float(h["elevation"]), 0.0)
    return float(h["ellipsoid"])


def encode(z: np.ndarray) -> tuple[bytes, float]:
    """(int16 little-endian bytes, offsetM): decimetres over an offset that centres the range."""
    fin = np.isfinite(z)
    off = float(round((np.nanmin(z) + np.nanmax(z)) / 2)) if fin.any() else 0.0
    if fin.any() and (np.nanmax(z) - np.nanmin(z)) / 2 > 32767 * SCALE_M:
        raise ValueError(f"terrain range {np.nanmin(z):.0f}-{np.nanmax(z):.0f} m is over int16 decimetres")
    q = np.full(z.shape, NODATA, np.int32)
    q[fin] = np.clip(np.round((z[fin] - off) / SCALE_M), NODATA + 1, 32767)
    return q.astype("<i2").tobytes(), off


def export(data: Path, slug: str, out: Path, samples: list[dict]) -> dict:
    """terrain/ground.bin in the web package `out`; returns manifest.terrain."""
    spec = grid_spec(samples)
    z = fetch(samples, spec, data / "journeys" / slug / f"terrain-{STEP_M:g}m-{CORRIDOR_M:g}m.npz")
    raw, off = encode(z)
    f = out / FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.replace(f)
    man = manifest_part(spec, off)
    (f.parent / "ground.json").write_text(json.dumps(man, indent=1), encoding="utf-8")  # the manifest's copy
    log(f"{f}: {len(raw) / 1e6:.2f} MB, {spec['w']}x{spec['h']}, {int(np.isfinite(z).sum())} cells with ground")
    return man


def manifest_part(spec: dict, offset_m: float) -> dict:
    return {"file": FILE, "format": "int16le", "w": spec["w"], "h": spec["h"], "bytes": spec["w"] * spec["h"] * 2, "lat0": round(spec["lat0"], 9),
            "lon0": round(spec["lon0"], 9), "dLat": spec["dLat"], "dLon": spec["dLon"], "stepM": spec["stepM"],
            "scaleM": SCALE_M, "offsetM": offset_m, "nodata": NODATA, "datum": "WGS84 ellipsoid (Re:Earth)",
            "corridorM": spec["corridorM"],
            "about": "height = offsetM + value * scaleM; row 0 the south edge (lat0), column 0 the west edge (lon0), "
                     "row-major; nodata outside the corridor; the sea at its surface (the geoid)"}


def read(out: Path, man: dict) -> np.ndarray:
    """ground.bin back as (h, w) metres, NaN for nodata (tests; the player does the same)."""
    q = np.frombuffer((out / man["file"]).read_bytes(), "<i2").reshape(man["h"], man["w"]).astype(float)
    return np.where(q == man["nodata"], np.nan, man["offsetM"] + q * man["scaleM"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--fetch-only", action="store_true", help="fetch and cache the heights; write nothing in the package")
    a = ap.parse_args(argv)
    data = Path(a.data)
    rail = None
    for f in (data.parent / "rails" / f"{a.slug}.json", ROOT / "rails" / f"{a.slug}.json"):
        if f.exists():
            rail = json.loads(f.read_text(encoding="utf-8"))
            break
    if rail is None:
        raise SystemExit(f"no Rail for {a.slug}")
    if a.fetch_only:
        spec = grid_spec(rail["samples"])
        fetch(rail["samples"], spec, data / "journeys" / a.slug / f"terrain-{STEP_M:g}m-{CORRIDOR_M:g}m.npz")
        return 0
    print(json.dumps(export(data, a.slug, data / "web" / a.slug, rail["samples"]), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
