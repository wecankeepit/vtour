"""Journey engine MCP server (stdio): plan_journey and its companions.

    .venv\\Scripts\\python -m engine.mcp_server

Registered for Claude Code in journey-engine/.mcp.json. Tools take place names,
never coordinates; geocoding, routing and ranking stay deterministic code.
stdout carries the protocol, so every log line goes to stderr.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from mcp.server.mcpserver import MCPServer

ROOT = Path(__file__).resolve().parents[1]
RAILS = ROOT / "rails"

server = MCPServer(
    name="journey-engine",
    instructions=(
        "Plans walking and cycling journeys in Baltimore as Rails (dense routes with heritage stops) "
        "for the bird's-eye and street-level players. Pass place names, never coordinates. "
        "plan_journey takes the request schema from docs/PLAN.md; planning takes one to three minutes."
    ),
)


def _rail_summary(r: dict) -> dict:
    st = r["stats"]
    return {"slug": r["slug"], "title": r["title"], "lengthM": st["lengthM"], "detourPct": st["detourPct"],
            "scenicSharePct": st["scenicSharePct"], "why": st.get("why"), "stops": len(r["stops"]),
            "mode": r["router"]["profile"], "model": r["router"]["model"],
            "coverage": (r.get("imagery") or {}).get("coverage")}


@server.tool()
def plan_journey(request: dict, index_imagery: bool = True) -> dict:
    """Plan a journey from a request object and write rails/<slug>.json.

    request fields (docs/PLAN.md "Intent layer"): origin {query}, destination {query} (place names only),
    mode foot|bike, model scenic-walk|easy-walk|scenic-ride, theme historic|waterfront|architecture|industry|null,
    stops {count 0-8}, perspective air|street, pace stroll|walk|brisk|ride,
    constraints {maxDetourPct 0-150, avoid [stairs|hills|unpaved|arterials]}, preferImagery 0-1.
    Missing fields take defaults. Returns the Rail path, a summary, imagery coverage, the stops and provenance.
    """
    from . import intent
    from .export import write_all
    from .imagery import run as run_index
    from .planner import plan

    req = intent.validate(request)
    rail = plan(req["origin"]["query"], req["destination"]["query"], req["mode"], req["model"], req["theme"],
                req["stops"]["count"], req["constraints"]["maxDetourPct"], prefer_imagery=req["preferImagery"])
    rail["request"] = {**req, "parser": "caller (MCP)"}
    paths = write_all(rail, RAILS)
    coverage = run_index(rail["slug"], RAILS)["coverage"] if index_imagery else None
    summary = {**_rail_summary(rail), "coverage": coverage}
    return {
        "railPath": str(paths["rail"]),
        "mapPath": str(paths.get("map", "")),
        "summary": summary,
        "coverage": coverage,
        "stops": [{"title": s["title"], "s": s["s"], "caption": s.get("caption"), "story": s["story"],
                   "sourceUrl": s["sourceUrl"]} for s in rail["stops"]],
        "provenance": rail["provenance"],
    }


@server.tool()
def find_prior_stops(origin: str, destination: str, theme: str | None = None, limit: int = 10) -> list[dict]:
    """Explore Baltimore Heritage sites in the corridor between two named places, ranked by theme match
    and distance from the straight line. Returns ids, names and story links (no routing)."""
    from . import geocode
    from .geo import to_metric
    from .planner import corridor
    from .seeds import heritage
    from shapely.geometry import LineString, Point

    a, b = geocode.geocode(origin), geocode.geocode(destination)
    corr, _ = corridor(a, b, 40)
    line = LineString([to_metric(a["lon"], a["lat"]), to_metric(b["lon"], b["lat"])])
    tours: dict[int, list[str]] = {}
    for t in heritage.tours():
        for iid in t["itemIds"]:
            tours.setdefault(iid, []).append(t["title"])
    out = []
    for s in heritage.items():
        p = Point(*to_metric(s["lon"], s["lat"]))
        if not corr.contains(p):
            continue
        d = line.distance(p)
        score = heritage.theme_score(s, theme, tours.get(s["id"], [])) / (1 + 2 * d / 1000)
        out.append({"source": "explore.baltimoreheritage.org", "id": s["id"], "name": s["title"],
                    "subtitle": s["subtitle"], "distanceFromLineM": round(d), "significance": round(score, 3),
                    "tours": tours.get(s["id"], []), "storyUrl": f"{heritage.BASE}/items/show/{s['id']}",
                    "license": heritage.LICENSE})
    out.sort(key=lambda x: -x["significance"])
    return out[: max(1, min(50, limit))]


@server.tool()
def get_coverage(slug: str) -> dict:
    """Street-level imagery coverage of a Rail: Mapillary, Street View fallback and uncovered metres, and gaps."""
    p = RAILS / f"{slug}.coverage.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    r = json.loads((RAILS / f"{slug}.json").read_text(encoding="utf-8"))
    return r.get("imagery") or {"error": f"{slug} has no imagery index yet; plan_journey with index_imagery=true"}


@server.tool()
def list_rails() -> list[dict]:
    """Rails already planned, with length, stops and coverage."""
    out = []
    for p in sorted(RAILS.glob("*.json")):
        if p.name.endswith((".coverage.json",)):
            continue
        try:
            out.append(_rail_summary(json.loads(p.read_text(encoding="utf-8"))))
        except (KeyError, json.JSONDecodeError):
            continue
    return out


if __name__ == "__main__":
    server.run("stdio")
