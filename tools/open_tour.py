"""A small tour made only from pictures that anyone may share: 360 degree photos from Panoramax (panoramax.fr), under each
picture's own open licence, and an OpenStreetMap map. No Google imagery, no key and no account, so the finished folder
may be put on the web with its credits (the app shows them on every picture).

  python -m tools.open_tour make tools/open-tours/<name>.json     # writes data/demo/<slug>/ and data/demo/index.json

To find a walk, look at the map on https://api.panoramax.xyz: a picture's page names it and its sequence. Panoramax asks
programs not to search its map piece by piece; its weekly data file is there for a search over a large area.

The plan (JSON): slug, title, from, to ({text}), parts [{sequence, first?, last?}] (Panoramax sequence and picture ids,
in the order walked; a part whose first comes after its last is walked backwards), spacingM, and stops
[{title, lat, lon, text, source, sourceUrl, pitch?, picture?, heading?}], in any order. A stop is at the picture
nearest to its place, or at the picture that it names, and looks toward lat, lon, where its dot stands on the map,
or to its heading (degrees from north). The result is a vtour-package/1, as
engine/webexport.py writes it, with no clips, no narration and no film: a stop's text is shown to be read.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import sys
import time
from pathlib import Path

import requests
from PIL import Image

from engine import inlay, net
from engine import open_imagery as OI
from engine.stop_panos import bearing

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.panoramax.xyz/api"
# Licences that allow sharing a smaller copy with the maker's name.
OPEN = {"CC-BY-SA-4.0": "CC BY-SA 4.0", "CC-BY-4.0": "CC BY 4.0", "etalab-2.0": "Licence Ouverte 2.0"}
SPACING_M = 7.0
GAP_MAX_M = 40.0          # a longer jump between two pictures is no walk
PANO_W, LO_W = 4096, 1024
READ_WPS = 2.6            # words a second, how long a stop's text stays


def metres(a, b) -> float:
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((b[0] - a[0]), (b[1] - a[1]) * k) * 111194.93


def is_360(item: dict) -> bool:
    pr = item.get("properties") or {}
    fov = (pr.get("pers:interior_orientation") or {}).get("field_of_view")
    return fov == 360 or (pr.get("exif") or {}).get("Xmp.GPano.ProjectionType") in OI.SPHERICAL


def sequence_items(sid: str) -> list[dict]:
    url, items = f"{API}/collections/{sid}/items?limit=1000", []
    while url:
        r = net.get(url, timeout=90)
        r.raise_for_status()
        doc = r.json()
        items += doc["features"]
        url = next((x["href"] for x in doc.get("links", []) if x.get("rel") == "next"), None)
    return [i for i in items if is_360(i)]


def part_items(part: dict) -> list[dict]:
    items = sequence_items(part["sequence"])
    ids = [i["id"] for i in items]
    a = ids.index(part["first"]) if part.get("first") else 0
    b = ids.index(part["last"]) if part.get("last") else len(ids) - 1
    return items[a:b + 1] if a <= b else items[b:a + 1][::-1]


def makers(item: dict) -> str:
    ps = item.get("providers") or []
    who = next((p["name"] for p in ps if "producer" in (p.get("roles") or [])), None)
    return who or (item.get("properties") or {}).get("geovisio:producer") or ""


def choose(plan: dict) -> list[dict]:
    """The pictures along the way, about spacingM apart, each with its place on the route (s, metres)."""
    spacing, out = plan.get("spacingM", SPACING_M), []
    for it in (i for part in plan["parts"] for i in part_items(part)):
        lon, lat = it["geometry"]["coordinates"][:2]
        pr = it["properties"]
        if pr.get("view:azimuth") is None:
            continue
        if pr.get("license") not in OPEN:
            raise SystemExit(f"{it['id']}: licence {pr.get('license')!r} is not one of {sorted(OPEN)}")
        who = makers(it)
        if not who:
            raise SystemExit(f"{it['id']}: no maker named, so it can't be credited")
        d = metres((out[-1]["lat"], out[-1]["lon"]), (lat, lon)) if out else 0.0
        if out and d < spacing:
            continue
        if d > GAP_MAX_M:
            raise SystemExit(f"{d:.0f} m between {out[-1]['id']} and {it['id']}: choose the parts closer together")
        out.append({"id": it["id"], "lat": lat, "lon": lon, "s": (out[-1]["s"] if out else 0.0) + d,
                    "date": (pr.get("datetime") or "")[:10], "credit": who, "license": OPEN[pr["license"]],
                    "centerHeading": pr["view:azimuth"], "picture": (it["assets"].get("hd") or it["assets"]["sd"])["href"],
                    "url": f"https://api.panoramax.xyz/#focus=pic&pic={it['id']}"})
    if len(out) < 3:
        raise SystemExit("fewer than three pictures")
    for k, p in enumerate(out):   # the way ahead, from the picture before to the one after
        a, b = out[max(0, k - 1)], out[min(len(out) - 1, k + 1)]
        p["heading"] = round(bearing(a["lat"], a["lon"], b["lat"], b["lon"]), 1)
    return out


def pictures(panos: list[dict], out: Path) -> None:
    for d in ("panos", "panos-lo"):
        (out / d).mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(panos):
        hi, lo = out / "panos" / f"{i:03d}.jpg", out / "panos-lo" / f"{i:03d}.jpg"
        stamp = hi.with_suffix(".id")
        if hi.exists() and lo.exists() and stamp.exists() and stamp.read_text() == p["id"]:
            continue
        r = requests.get(p["picture"], timeout=120, headers={"User-Agent": net.USER_AGENT})
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if im.width != 2 * im.height:
            raise SystemExit(f"{p['id']}: {im.width}x{im.height} is not a whole sphere")
        w = min(PANO_W, im.width)
        im.resize((w, w // 2), Image.LANCZOS).save(hi, quality=80, progressive=True)
        im.resize((LO_W, LO_W // 2), Image.LANCZOS).save(lo, quality=70)
        stamp.write_text(p["id"])
        print(f"\rpictures {i + 1}/{len(panos)}", end="", flush=True)
        time.sleep(0.2)
    print()
    for f in (f for d in ("panos", "panos-lo") for f in (out / d).iterdir() if int(f.stem) >= len(panos)):
        f.unlink()


def stops_of(plan: dict, panos: list[dict]) -> list[dict]:
    out = []
    for st in plan["stops"]:
        k = min(range(len(panos)), key=lambda i: metres((panos[i]["lat"], panos[i]["lon"]), (st["lat"], st["lon"])))
        if st.get("picture"):
            k = next((i for i, p in enumerate(panos) if p["id"] == st["picture"]), None)
            if k is None:
                raise SystemExit(f"{st['title']}: its picture {st['picture']} is not on the walk")
        p = panos[k]
        out.append({"title": st["title"], "s": p["s"], "lat": st["lat"], "lon": st["lon"], "pano": k,
                    "heading": st.get("heading", round(bearing(p["lat"], p["lon"], st["lat"], st["lon"]), 1)), "pitch": st.get("pitch", 0.0),
                    "text": st["text"], "source": st.get("source"), "sourceUrl": st.get("sourceUrl"),
                    "narration": None, "narrationS": round(max(5.0, len(st["text"].split()) / READ_WPS), 1)})
    out.sort(key=lambda x: x["s"])
    if len({x["pano"] for x in out}) < len(out):
        raise SystemExit("two stops at one picture: move one, or name its \"picture\"")
    return [{"i": i, "id": f"stop-{i}", **x} for i, x in enumerate(out)]


def make(plan: dict, dest: Path) -> Path:
    import cv2
    out = dest / plan["slug"]
    panos = choose(plan)
    stops = stops_of(plan, panos)
    print(f"{len(panos)} pictures, {panos[-1]['s']:.0f} m, {len(stops)} stops")
    pictures(panos, out)
    rail = {"slug": plan["slug"], "title": plan["title"], "samples": [{k: p[k] for k in ("s", "lat", "lon")} for p in panos], "stops": stops}
    work = net.DATA / "journeys" / plan["slug"]
    made = inlay.write_from_rail(rail, work)
    if made["note"]:
        raise SystemExit(f"the map has no streets: {made['note']}")
    (out / "inlay.json").write_bytes((work / "inlay.json").read_bytes())
    ctx = json.loads((work / "inlay-context.json").read_text(encoding="utf-8"))
    pos = [{"lat": panos[0]["lat"], "lon": panos[0]["lon"], "s": 0.0, "fraction": 0.0, "phase": "title", "stop": None}]
    cv2.imwrite(str(out / "minimap.png"), inlay.Inlay(rail, pos, 1920, 1080, ctx, mf=inlay.MapFrame(**made["map"])).base)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    man = {"format": "vtour-package/1", "slug": plan["slug"], "title": plan["title"], "lengthM": round(panos[-1]["s"], 1), "createdAt": now,
           "layout": "street",
           "panos": [{"i": i, **{k: p[k] for k in ("id", "s", "lat", "lon", "date", "heading", "centerHeading", "credit", "license", "url")},
                      "provider": "panoramax", "file": f"panos/{i:03d}.jpg", "lo": f"panos-lo/{i:03d}.jpg"} for i, p in enumerate(panos)],
           "steps": [{"i": i, "key": f"{i:03d}", "a": i, "b": i + 1, "s0": a["s"], "s1": b["s"], "gapM": round(b["s"] - a["s"], 2),
                      "clip": None, "rev": None, "flags": []} for i, (a, b) in enumerate(zip(panos, panos[1:]))],
           "clip": {"frames": 81, "fps": 16, "w": 832, "h": 480, "hfovDeg": 90.0, "pitchDeg": 0.0},
           "stops": stops, "spurs": [], "drone": None, "minimap": {"base": "minimap.png", "inlay": "inlay.json", "supersample": 2},
           "hasClips": False, "hasDrone": False,
           "attribution": [f"Imagery: Panoramax, {w}, {lic}, made smaller" for w, lic in sorted({(p["credit"], p["license"]) for p in panos})]
                          + ["Map: OpenStreetMap contributors, ODbL"] + sorted({f"Text: after {s['source']}" for s in stops if s.get("source")})}
    (out / "manifest.json").write_text(json.dumps(man, indent=1, ensure_ascii=False), encoding="utf-8")
    # The library's picture: the look at the first stop.
    first = stops[0]
    im = Image.open(out / "panos" / f"{first['pano']:03d}.jpg")
    x = ((first["heading"] - panos[first["pano"]]["centerHeading"]) % 360 / 360 + 0.5) % 1 * im.width
    w, h = im.width // 4, im.width // 4 * 9 // 16
    roll = Image.new("RGB", (w, h))
    top = int(im.height * 0.47 - h / 2)
    for dx in (0, im.width, -im.width):
        roll.paste(im, (int(w / 2 - x + dx), -top))
    roll.resize((640, 360), Image.LANCZOS).save(out / "thumb.jpg", quality=80)
    index = dest / "index.json"
    tours = [t for t in (json.loads(index.read_text(encoding="utf-8")) if index.exists() else []) if t["slug"] != plan["slug"]]
    tours.insert(0, {"slug": plan["slug"], "title": plan["title"], "createdAt": now, "lengthM": man["lengthM"], "stops": len(stops),
                     "hasClips": False, "hasDrone": False, "from": plan["from"], "to": plan["to"], "thumb": f"tours/{plan['slug']}/thumb.jpg"})
    index.write_text(json.dumps(tours, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["make"])
    ap.add_argument("plan", help="the plan file")
    ap.add_argument("--out", default=str(ROOT / "data" / "demo"))
    a = ap.parse_args()
    print(make(json.loads(Path(a.plan).read_text(encoding="utf-8")), Path(a.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
