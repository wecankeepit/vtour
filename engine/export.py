"""Exports from a Rail: GeoJSON, KML (LineString plus a placemark per stop), and a
Leaflet review map for checking the route before playback."""
from __future__ import annotations

import html
import json
from pathlib import Path

from shapely.geometry import box, mapping, shape

DEBUG_DIR = Path(__file__).resolve().parents[1] / "data" / "rails-debug"


def geojson(r: dict) -> dict:
    line = [[p["lon"], p["lat"], p["groundM"]] for p in r["samples"]]
    feats = [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": line},
              "properties": {"name": r["title"], "lengthM": r["stats"]["lengthM"], "model": r["router"]["model"]}}]
    for st in r["stops"]:
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [st["lon"], st["lat"]]},
                      "properties": {k: st[k] for k in ("id", "title", "s", "story", "sourceUrl")}})
    for k in ("origin", "destination"):
        e = r["endpoints"][k]
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [e["lon"], e["lat"]]},
                      "properties": {"role": k, "title": e["query"]}})
    return {"type": "FeatureCollection", "features": feats,
            "properties": {"attribution": r["provenance"]["attribution"]}}


def kml(r: dict, every: int = 2) -> str:
    """LineString relative to ground (Earth Studio camera target path) plus stop placemarks."""
    pts = r["samples"][::every] + [r["samples"][-1]]
    coords = " ".join(f"{p['lon']:.7f},{p['lat']:.7f},2" for p in pts)
    marks = []
    for st in r["stops"]:
        desc = f"{html.escape(st['story'])}<br/><a href=\"{st['sourceUrl']}\">{st['source']}</a>"
        marks.append(f"""  <Placemark><name>{html.escape(st['title'])}</name>
    <description><![CDATA[{desc}]]></description>
    <Point><coordinates>{st['lon']:.7f},{st['lat']:.7f},0</coordinates></Point></Placemark>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>{html.escape(r['title'])}</name>
  <description>{html.escape('; '.join(r['provenance']['attribution']))}</description>
  <Style id="rail"><LineStyle><color>ff2b6bff</color><width>4</width></LineStyle></Style>
  <Placemark><name>Rail</name><styleUrl>#rail</styleUrl>
    <LineString><tessellate>1</tessellate><altitudeMode>relativeToGround</altitudeMode>
      <coordinates>{coords}</coordinates></LineString></Placemark>
{chr(10).join(marks)}
</Document>
</kml>
"""


def review_map(r: dict, debug: dict) -> str:
    """Self-contained Leaflet page: scenic features, heat areas, baseline and Rail, stops."""
    w, s, e, n = (min(p["lon"] for p in r["samples"]), min(p["lat"] for p in r["samples"]),
                  max(p["lon"] for p in r["samples"]), max(p["lat"] for p in r["samples"]))
    clip = box(w - 0.01, s - 0.01, e + 0.01, n + 0.01)
    features = []
    for f in debug["scenicFeatures"]:
        g = shape(f["geom"]).intersection(clip)
        if g.is_empty:
            continue
        g = g.simplify(0.00004)
        features.append({"type": "Feature", "geometry": mapping(g), "properties": {"kind": f["kind"], "name": f["name"]}})
    data = {
        "rail": [[p["lat"], p["lon"]] for p in r["samples"][::2]],
        "baseline": [[c[1], c[0]] for c in debug["baseline"]],
        "areas": [{"id": a["id"], "geometry": a["geometry"]} for a in debug["heatAreas"]],
        "features": {"type": "FeatureCollection", "features": features},
        "stops": [{k: st[k] for k in ("title", "lat", "lon", "s", "story", "sourceUrl")} for st in r["stops"]],
        "endpoints": [[r["endpoints"][k]["lat"], r["endpoints"][k]["lon"], r["endpoints"][k]["query"]]
                      for k in ("origin", "destination")],
        "stats": r["stats"],
        "title": r["title"],
    }
    return MAP_TEMPLATE.replace("__DATA__", json.dumps(data))


MAP_TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rail review map</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  html, body, #map { margin: 0; height: 100%; font: 13px system-ui, sans-serif; }
  .panel { position: absolute; z-index: 1000; top: 10px; right: 10px; background: #fff; padding: 10px 12px;
           border-radius: 6px; box-shadow: 0 1px 4px rgba(0,0,0,.3); max-width: 330px; line-height: 1.45; }
  .panel h1 { font-size: 14px; margin: 0 0 6px; }
  .sw { display: inline-block; width: 14px; height: 4px; vertical-align: middle; margin-right: 6px; }
  .num { background: #c2185b; color: #fff; border-radius: 50%; width: 20px; height: 20px; line-height: 20px;
         text-align: center; font-weight: 700; border: 2px solid #fff; box-shadow: 0 0 2px #000; }
</style></head>
<body><div id="map"></div><div class="panel" id="panel"></div>
<script>
const D = __DATA__;
const map = L.map('map', { zoomControl: true }).fitBounds(L.latLngBounds(D.rail), { padding: [30, 30] });
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, opacity: 0.55,
  attribution: '&copy; OpenStreetMap contributors' }).addTo(map);
const heatColors = { heat_1: '#ffe0b2', heat_2: '#ffb74d', heat_3: '#f57c00' };
D.areas.forEach(a => L.geoJSON(a.geometry, { style: { color: heatColors[a.id], weight: 0, fillOpacity: a.id === 'heat_1' ? 0.15 : 0.3 } }).addTo(map));
L.geoJSON(D.features, { style: f => ({
  park: { color: '#2e7d32', weight: 0.5, fillColor: '#66bb6a', fillOpacity: 0.45 },
  water: { color: '#1565c0', weight: 1, fillColor: '#64b5f6', fillOpacity: 0.5 },
  pier: { color: '#5d4037', weight: 1, fillColor: '#a1887f', fillOpacity: 0.5 } }[f.properties.kind]) }).addTo(map);
L.polyline(D.baseline, { color: '#424242', weight: 3, dashArray: '6 6', opacity: 0.8 }).addTo(map);
const rail = L.polyline(D.rail, { color: '#d50000', weight: 5, opacity: 0.9 }).addTo(map);
D.stops.forEach((s, i) => L.marker([s.lat, s.lon], { icon: L.divIcon({ className: '', html: `<div class="num">${i + 1}</div>`, iconSize: [24, 24] }) })
  .bindPopup(`<b>${s.title}</b><br>${s.story}<br><a href="${s.sourceUrl}">source</a>`).addTo(map));
D.endpoints.forEach(([lat, lon, q], i) => L.circleMarker([lat, lon], { radius: 8, color: '#000', fillColor: i ? '#000' : '#fff', fillOpacity: 1 }).bindTooltip(q).addTo(map));
const st = D.stats, pct = v => (100 * v).toFixed(0) + '%';
const major = sh => pct(['primary','secondary','trunk'].reduce((t, k) => t + (sh[k] || 0), 0));
const paths = sh => pct(['footway','path','pedestrian','cycleway','living_street','steps'].reduce((t, k) => t + (sh[k] || 0), 0));
document.getElementById('panel').innerHTML = `<h1>${D.title}</h1>
<div><span class="sw" style="background:#d50000"></span>Rail ${(st.lengthM/1000).toFixed(2)} km, detour ${st.detourPct}%</div>
<div><span class="sw" style="background:#424242"></span>Shortest route ${(st.baselineLengthM/1000).toFixed(2)} km</div>
<div style="margin-top:6px">Within 40 m of parks, water, piers, named paths:<br><b>${st.scenicSharePct}%</b> (shortest: ${st.baselineScenicSharePct}%)</div>
<div>Primary/secondary roads: <b>${major(st.roadClassShare)}</b> (shortest: ${major(st.baselineRoadClassShare)})</div>
<div>Footway/path/cycleway: <b>${paths(st.roadClassShare)}</b> (shortest: ${paths(st.baselineRoadClassShare)})</div>
<div>Heat score ${st.heatScore} (shortest: ${st.baselineHeatScore})</div>
<div style="margin-top:6px">${D.stops.map((s, i) => `${i + 1}. ${s.title}`).join('<br>')}</div>
<div style="margin-top:6px;color:#666">Orange: heat areas · green: parks · blue: water</div>`;
</script></body></html>
"""


def write_all(r: dict, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    debug = r.pop("_debug", None)
    slug = r["slug"]
    paths = {"rail": out_dir / f"{slug}.json", "geojson": out_dir / f"{slug}.geojson", "kml": out_dir / f"{slug}.kml"}
    paths["rail"].write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")
    paths["geojson"].write_text(json.dumps(geojson(r)), encoding="utf-8")
    paths["kml"].write_text(kml(r), encoding="utf-8")
    if debug:
        # Kept outside rails/ (gitignored) so the review map can be redrawn without re-planning.
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        (DEBUG_DIR / f"{slug}.json").write_text(json.dumps(debug), encoding="utf-8")
        paths["map"] = out_dir / f"{slug}.map.html"
        paths["map"].write_text(review_map(r, debug), encoding="utf-8")
    return paths


def redraw_map(slug: str, out_dir: Path) -> Path:
    r = json.loads((out_dir / f"{slug}.json").read_text(encoding="utf-8"))
    debug = json.loads((DEBUG_DIR / f"{slug}.json").read_text(encoding="utf-8"))
    p = out_dir / f"{slug}.map.html"
    p.write_text(review_map(r, debug), encoding="utf-8")
    return p
