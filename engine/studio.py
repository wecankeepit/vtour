"""Earth Studio round trip, export side.

`rails/<slug>.kml` (written with every Rail) is the file to import into Earth
Studio: a LineString relative to ground plus a placemark per stop, usable as a
camera target path. This module adds a synthetic 3D camera export in the JSON
shape Earth Studio produces (as read by EarthStudioTools), flown along the
Rail, so the player's importer can be exercised before a real Studio export
exists. It is marked `"synthetic": true`.

    .venv\\Scripts\\python -m engine studio <slug> [--height 250] [--back 300] [--fps 30] [--seconds 40]
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from pyproj import Transformer

_ecef = Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)


def _rel(lon, lat, alt):
    """Earth Studio's relative encoding of a track point coordinate."""
    return [{"value": {"relative": (lon + 180) / 360}}, {"value": {"relative": (lat + 89.9999) / 179.9998}},
            {"value": {"relative": (alt - 1) / 65117481}}]


def synthetic_export(rail: dict, height=250.0, back=300.0, fps=30, seconds=40.0) -> dict:
    S = rail["samples"]
    s = np.array([p["s"] for p in S])
    n = int(fps * seconds)
    out_frames = []
    for i in range(n):
        sv = s[-1] * i / max(1, n - 1)
        j = int(np.clip(np.searchsorted(s, sv), 0, len(S) - 1))
        p = S[j]
        b = math.radians(p["heading"] + 180)
        lat = p["lat"] + back * math.cos(b) / 111195
        lon = p["lon"] + back * math.sin(b) / (111195 * math.cos(math.radians(p["lat"])))
        alt = p["groundEllM"] + height
        x, y, z = _ecef.transform(lon, lat, alt)
        out_frames.append({"position": {"x": x, "y": y, "z": z},
                           "rotation": {"x": 0, "y": 0, "z": 0},
                           "coordinate": {"latitude": lat, "longitude": lon, "altitude": alt}})
    mid = S[len(S) // 2]
    tx, ty, tz = _ecef.transform(mid["lon"], mid["lat"], mid["groundEllM"])
    return {
        "synthetic": True,
        "altitudeDatum": "ellipsoid",
        "source": f"journey-engine synthetic export of {rail['slug']} (Earth Studio JSON shape)",
        "numFrames": n - 1, "frameRate": fps,
        "cameraFrames": out_frames,
        "trackPoints": [{"name": f"{rail['title']} midpoint", "position": {"x": tx, "y": ty, "z": tz},
                         "coordinate": {"position": {"attributes": _rel(mid["lon"], mid["lat"], mid["groundEllM"])}}}],
    }


def run(slug: str, rails_dir: Path, **kw) -> Path:
    rail = json.loads((rails_dir / f"{slug}.json").read_text(encoding="utf-8"))
    out = rails_dir / f"{slug}.studio.json"
    out.write_text(json.dumps(synthetic_export(rail, **kw)), encoding="utf-8")
    return out
