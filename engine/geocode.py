"""Keyless geocoding through Nominatim: one request per endpoint, cached on disk."""
from __future__ import annotations

from . import net

NOMINATIM = "https://nominatim.openstreetmap.org/search"
# Bias toward Baltimore without excluding results just outside the city.
BALTIMORE_VIEWBOX = "-76.80,39.45,-76.45,39.15"


def geocode(query: str) -> dict:
    params = {"q": query, "format": "jsonv2", "limit": 1, "viewbox": BALTIMORE_VIEWBOX,
              "bounded": 0, "countrycodes": "us"}
    hits = net.cached_json("geocode", NOMINATIM, params=params, max_age_days=365)
    if not hits:
        raise LookupError(f"Nominatim found nothing for {query!r}; try a fuller name")
    h = hits[0]
    return {"query": query, "lat": float(h["lat"]), "lon": float(h["lon"]),
            "displayName": h.get("display_name", ""), "osm": f"{h.get('osm_type')}/{h.get('osm_id')}",
            "source": "Nominatim (OpenStreetMap contributors, ODbL)"}
