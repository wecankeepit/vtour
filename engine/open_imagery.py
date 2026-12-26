"""Open street-level imagery beside Mapillary: Panoramax and KartaView.

Both are keyless and license their pictures CC BY-SA 4.0 (Panoramax per
picture; other instances may use etalab-2.0), so pictures may be stored with
attribution. The index records only ids, positions, dates and whether a
picture is 360; the enrichment fetch (qa/worker3_enrich.py) downloads them.

- Panoramax: the federated STAC search (api.panoramax.xyz/api/search) by
  CELL_DEG cells, split when a cell returns PX_LIMIT pictures.
- KartaView (ex OpenStreetCam): the v1 nearby-photos query every KV_STEP_M
  along the Rail. The v2 box query answers "Restricted access!" without a
  token, and api.openstreetcam.org fails TLS (hostname mismatch).

Responses are cached under data/cache/{panoramax,kartaview}.
"""
from __future__ import annotations

import json
import math
import time

import shapely

from . import net

PX_SEARCH = "https://api.panoramax.xyz/api/search"
PX_CELL_DEG = 0.002
PX_LIMIT = 1000
KV_NEARBY = "https://api.kartaview.org/1.0/list/nearby-photos/"
KV_STEP_M = 80.0
KV_RADIUS_M = 60.0
SPHERICAL = {"spherical", "equirectangular"}


def cells(area, deg):
    """deg-sized lon/lat boxes covering `area` (a lon/lat shapely geometry)."""
    w, s, e, n = area.bounds
    for i in range(int(math.floor(w / deg)), int(math.ceil(e / deg))):
        for j in range(int(math.floor(s / deg)), int(math.ceil(n / deg))):
            b = (i * deg, j * deg, (i + 1) * deg, (j + 1) * deg)
            if shapely.box(*b).intersects(area):
                yield b


def _px_cell(b, seen, depth=0):
    params = {"bbox": ",".join(f"{v:.6f}" for v in b), "limit": PX_LIMIT}
    cp = net.cache_path("panoramax", PX_SEARCH + json.dumps(params, sort_keys=True))
    if cp.exists():
        feats = json.loads(cp.read_text(encoding="utf-8"))
    else:
        r = net.get(PX_SEARCH, params=params, timeout=90)
        r.raise_for_status()
        feats = []
        for f in r.json().get("features", []):
            pr = f.get("properties") or {}
            ex = pr.get("exif") or {}
            feats.append({"id": f["id"], "collection": f.get("collection"), "lon": f["geometry"]["coordinates"][0],
                          "lat": f["geometry"]["coordinates"][1], "datetime": pr.get("datetime"),
                          "license": pr.get("license"), "azimuth": pr.get("view:azimuth"),
                          "projection": ex.get("Xmp.GPano.ProjectionType") or "perspective",
                          "camera": " ".join(x for x in (ex.get("Exif.Image.Make"), ex.get("Exif.Image.Model")) if x),
                          "provider": ((f.get("providers") or [{}])[0] or {}).get("name"),
                          "quality": pr.get("quality:horizontal_accuracy")})
        cp.write_text(json.dumps(feats), encoding="utf-8")
    if len(feats) >= PX_LIMIT and depth < 4:
        mx, my = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        for q in ((b[0], b[1], mx, my), (mx, b[1], b[2], my), (b[0], my, mx, b[3]), (mx, my, b[2], b[3])):
            _px_cell(q, seen, depth + 1)
        return
    for f in feats:
        seen[f["id"]] = f


def panoramax(area) -> list[dict]:
    """Panoramax pictures in a lon/lat area: id, lat, lon, date (YYYY-MM),
    spherical, azimuth, sequence (collection), license, provider, camera."""
    seen: dict = {}
    for b in cells(area, PX_CELL_DEG):
        _px_cell(b, seen)
    return [{**f, "date": (f.get("datetime") or "")[:7] or None, "sequence": f.get("collection"),
             "spherical": f.get("projection") in SPHERICAL} for f in seen.values()]


def kartaview(samples) -> list[dict]:
    """KartaView photos near a Rail's samples: id, lat, lon, date, heading,
    fov, projection, gpsAccuracy, sequence, user."""
    seen: dict = {}
    k = -1.0
    for p in samples:
        if p["s"] < k:
            continue
        k = p["s"] + KV_STEP_M
        form = {"lat": f"{p['lat']:.6f}", "lng": f"{p['lon']:.6f}", "radius": int(KV_RADIUS_M)}
        cp = net.cache_path("kartaview", KV_NEARBY + json.dumps(form, sort_keys=True))
        if cp.exists():
            items = json.loads(cp.read_text(encoding="utf-8"))
        else:
            r = net._session.post(KV_NEARBY, data=form, timeout=90)
            r.raise_for_status()
            items = r.json().get("currentPageItems") or []
            cp.write_text(json.dumps(items), encoding="utf-8")
            time.sleep(0.3)
        for d in items:
            seen[d["id"]] = d
    out = []
    for d in seen.values():
        date = d.get("shot_date") or ""
        proj = (d.get("projection") or "unknown").lower()
        out.append({"id": d["id"], "sequence": d.get("sequence_id"), "lat": float(d["lat"]), "lon": float(d["lng"]),
                    "date": date[:7] if date and not date.startswith("0001") else None, "heading": d.get("heading"),
                    "fov": d.get("field_of_view"), "projection": d.get("projection") or "unknown",
                    "spherical": proj in SPHERICAL or proj == "sphere", "gpsAccuracy": d.get("gps_accuracy"),
                    "user": d.get("username")})
    return out
