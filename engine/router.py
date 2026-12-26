"""GraphHopper client: merges a named custom model with per-request heat areas."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "router" / "models"
GH_URL = "http://localhost:8989"
DETAILS = ("road_class", "road_environment", "surface", "foot_network", "urban_density", "street_name")


class RouterError(RuntimeError):
    pass


def load_model(name: str | None) -> dict:
    if not name:
        return {}
    path = MODELS / f"{name}.json"
    if not path.exists():
        raise RouterError(f"no custom model {name!r} in {MODELS}")
    return json.loads(path.read_text(encoding="utf-8"))


def with_areas(model: dict, areas: list[dict], distance_influence: float | None = None) -> dict:
    """Add GeoJSON polygons to a custom model, each boosting priority inside it.

    `areas` items: {"id": identifier, "geometry": GeoJSON Polygon or MultiPolygon,
    "multiply_by": float}. Nested areas multiply, so a hot core inside a warm
    ring gets both boosts.
    """
    m = copy.deepcopy(model)
    if distance_influence is not None:
        m["distance_influence"] = distance_influence
    if not areas:
        return m
    feats = m.setdefault("areas", {"type": "FeatureCollection", "features": []})["features"]
    rules = m.setdefault("priority", [])
    for a in areas:
        feats.append({"type": "Feature", "id": a["id"], "properties": {}, "geometry": a["geometry"]})
        rules.append({"if": f"in_{a['id']}", "multiply_by": str(round(a["multiply_by"], 3))})
    return m


def route(points: list[tuple[float, float]], profile: str = "foot", model: dict | None = None) -> dict:
    """points are (lat, lon). Returns the first GraphHopper path with 3D coordinates."""
    body = {
        "points": [[lon, lat] for lat, lon in points],
        "profile": profile,
        "points_encoded": False,
        "elevation": True,
        "instructions": False,
        "calc_points": True,
        "details": list(DETAILS),
    }
    if model:
        body["custom_model"] = model
    try:
        r = requests.post(f"{GH_URL}/route", json=body, timeout=180)
    except requests.ConnectionError as e:
        raise RouterError(f"GraphHopper is not running at {GH_URL}; start it with router/run.ps1") from e
    data = r.json()
    if r.status_code != 200:
        raise RouterError(f"GraphHopper {r.status_code}: {data.get('message')}")
    return data["paths"][0]


def detail_shares(path: dict, key: str) -> dict[str, float]:
    """Share of route length per value of a path detail (from interval indices)."""
    from .geo import haversine_m
    coords = path["points"]["coordinates"]
    seg = [haversine_m(a[1], a[0], b[1], b[0]) for a, b in zip(coords, coords[1:])]
    total = sum(seg) or 1.0
    out: dict[str, float] = {}
    for start, end, value in path.get("details", {}).get(key, []):
        out[str(value)] = out.get(str(value), 0.0) + sum(seg[start:end])
    return {k: round(v / total, 4) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}


def segment_values(path: dict, key: str) -> list:
    """Value of a path detail for every coordinate segment (None where GraphHopper gave none)."""
    n = len(path["points"]["coordinates"]) - 1
    out = [None] * n
    for start, end, value in path.get("details", {}).get(key, []):
        for i in range(start, min(end, n)):
            out[i] = value
    return out


def detail_ranges(path: dict, key: str, total_m: float | None = None) -> list[dict]:
    """Detail intervals as {s0, s1, value} in metres along the path, optionally
    rescaled so the last s matches the Rail's own length."""
    from .geo import haversine_m
    coords = path["points"]["coordinates"]
    cum = [0.0]
    for a, b in zip(coords, coords[1:]):
        cum.append(cum[-1] + haversine_m(a[1], a[0], b[1], b[0]))
    k = (total_m / cum[-1]) if total_m and cum[-1] else 1.0
    out = []
    for start, end, value in path.get("details", {}).get(key, []):
        s0, s1 = cum[start] * k, cum[min(end, len(cum) - 1)] * k
        if out and out[-1]["value"] == value and abs(out[-1]["s1"] - s0) < 0.5:
            out[-1]["s1"] = round(s1, 1)
        else:
            out.append({"s0": round(s0, 1), "s1": round(s1, 1), "value": value})
    return out


def info() -> dict:
    return requests.get(f"{GH_URL}/info", timeout=10).json()
