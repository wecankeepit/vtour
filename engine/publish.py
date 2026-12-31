"""Assemble a journey's deliverables from existing renders (no rendering).

    data/journeys/<slug>/
        trailer10-flat.mp4     the journey (dash-cam, default): Street View dwells at the stops joined
                               by the connector (hard cuts pano to pano at 12 a second, easing to 5 at
                               the stops; engine/connector.py), flat 1080p, with the inlay map of the
                               route (engine/inlay.py) since Nov 5, 2026 (--from-trailer, default
                               connector-inlay when that render exists, else connector)
        trailer10-flat-noinlay.mp4  the same journey without the inlay map (--from-noinlay, default
                               connector), kept beside it
        trailer10-flat-proxy.mp4  the dash-cam as it was before Nov 4, 2026: the 10x proxy-warped
                               hyperlapse (--from-proxy, default trailer10), kept for comparison
        full-1x-flat.mp4       optional: the whole walk at 1x on panoramas only, flat 1080p
                               (--from-full, default full1x)
        full-1x-360.mp4        the same as a 360 video
        street-follow-flat.mp4 experimental: 3D Tiles mesh between stops, panoramas at the stops
                               (--from-street-follow, default street-follow, falling back to tag hybrid)
        street-follow-360.mp4  the same as a 360 video
        journey.json         route, stops (dwell pano ids, dates, credits), and per file: timeline,
                             render settings and the package fingerprint it was rendered from
        README.txt           what each file is, 360 playback controls, credits, private-use note

Videos are hard links to the renders in data/renders/<package>/ (copies when a
link is not possible), so a journey folder costs no extra disk. data/ is
gitignored: these files hold Google Street View imagery for the owner's private
use (docs/PLAN.md, Oct 21, 2026) and are never committed, shared or uploaded.

    .venv\\Scripts\\python -m engine render <package> --publish [--from-trailer TAG] [--from-proxy TAG] [--from-full TAG] [--from-street-follow TAG]
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .bake360 import ffmpeg_exe
from .package import PACKAGES, SHARED
from .render import CREDITS, RENDERS

ROOT = Path(__file__).resolve().parents[1]
# A worker's git worktree (JE_SHARED_ROOT) publishes into the main checkout's journey folder and finds
# renders in its own data/renders first, then in the shared one.
JOURNEYS = SHARED / "data" / "journeys"
RENDER_DIRS = [RENDERS] + ([SHARED / "data" / "renders"] if SHARED.resolve() != ROOT.resolve() else [])


def _duration(path: Path) -> float | None:
    probe = Path(ffmpeg_exe()).with_name("ffprobe.exe")
    if not probe.exists():
        probe = probe.with_name("ffprobe")
    if not probe.exists():
        return None
    r = subprocess.run([str(probe), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return round(float(r.stdout.strip()), 2)
    except ValueError:
        return None


def _place(src: Path, dst: Path) -> str:
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


LEGACY_SLOTS = ("full-hybrid-flat.mp4", "full-hybrid-360.mp4")  # street-follow's slots before Oct 30, 2026


def publish(name: str, trailer: str | None = None, full: str = "full1x", street_follow: str = "street-follow",
            hybrid: str | None = None, proxy: str = "trailer10", noinlay: str = "connector",
            street_follow_360: str | None = None) -> dict:
    """hybrid= is the old name of street_follow=. trailer=None takes connector-inlay when that render
    exists, else connector."""
    street_follow = hybrid or street_follow
    if trailer is None:
        trailer = "connector-inlay" if (RENDERS / name / "connector-inlay.json").exists() else "connector"
    pdir = PACKAGES / name
    pkg_bytes = (pdir / "package.json").read_bytes()
    pkg = json.loads(pkg_bytes)
    rail = pkg["rail"]
    renders = RENDER_DIRS[0] / name
    out = JOURNEYS / rail["slug"]
    out.mkdir(parents=True, exist_ok=True)
    pano = {p["id"]: p for p in pkg["panos"]}
    stops = []
    for st in sorted(rail.get("stops", []), key=lambda x: x["s"]):
        dp = st.get("dwellPano") or {}
        p = pano.get(dp.get("panoId"), {})
        stops.append({"title": st.get("title"), "s": st.get("s"), "source": st.get("source"), "sourceUrl": st.get("sourceUrl"),
                      "dwellPano": {"panoId": dp.get("panoId"), "date": dp.get("date") or p.get("capturedAt"),
                                    "credit": p.get("credit") or dp.get("credit"), "heading": dp.get("heading"),
                                    "pitch": dp.get("pitch"), "lineOfSight": dp.get("lineOfSight")} if dp else None,
                      "unfilmed": dp.get("lineOfSight") is False})
    if not any((d / name / f"{street_follow}.json").exists() for d in RENDER_DIRS) and \
            any((d / name / "hybrid.json").exists() for d in RENDER_DIRS):
        street_follow = "hybrid"  # renders made before the rename
    for legacy in LEGACY_SLOTS:
        (out / legacy).unlink(missing_ok=True)
    plan = [("trailer10-flat.mp4", trailer, "flat"),
            *([("trailer10-flat-noinlay.mp4", noinlay, "flat")] if noinlay and noinlay != trailer else []),
            *([("trailer10-flat-proxy.mp4", proxy, "flat")] if proxy and proxy != trailer else []),
            ("full-1x-flat.mp4", full, "flat"), ("full-1x-360.mp4", full, "360"),
            ("street-follow-flat.mp4", street_follow, "flat"), ("street-follow-360.mp4", street_follow_360 or street_follow, "360")]
    files = {}
    # Another worker may have published a slot from its own renders (a worktree's data/renders):
    # a slot this checkout has no render for keeps the file and its entry instead of being cleared.
    prev_f = out / "journey.json"
    prev = json.loads(prev_f.read_text(encoding="utf-8")).get("files", {}) if prev_f.exists() else {}
    current_sha = hashlib.sha1(pkg_bytes).hexdigest()
    for fname, tag, kind in plan:
        renders = next((d / name for d in RENDER_DIRS if (d / name / f"{tag}-{kind}.mp4").exists()), RENDER_DIRS[0] / name)
        src = renders / f"{tag}-{kind}.mp4"
        meta_f = renders / f"{tag}.json"
        if not src.exists() or not meta_f.exists():
            if (out / fname).exists() and fname in prev:
                files[fname] = prev[fname]
            else:
                (out / fname).unlink(missing_ok=True)
            continue
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        how = _place(src, out / fname)
        at_render = meta.get("packageSha1")
        files[fname] = {
            "from": f"data/renders/{name}/{src.name}" if renders.parents[1] == SHARED / "data" else src.as_posix(),
            "placedAs": how, "bytes": src.stat().st_size,
            "durationS": _duration(src), "kind": "360 equirectangular 4096x2048, Spherical V1 metadata" if kind == "360"
            else "flat 1920x1080, 30 fps",
            "render": {**{k: meta.get(k) for k in ("mode", "transition", "hyperlapse", "connector", "heightM", "cruiseMps", "dwellS", "fps",
                                                   "renderS", "encoder", "endCard", "inlay", "camera")},
                       "mode": {"hybrid": "street-follow"}.get(meta.get("mode"), meta.get("mode") or "street")},
            "timeline": {"durationS": meta.get("timelineS"), "events": meta.get("events"), "stops": meta.get("stops")},
            "packageSha1AtRender": at_render,
            # Renders before 8e1f5e1 dwelled on the nearest pano, not the stop's dwellPano.
            "dwellPanosApplied": any("dwellPano" in st for st in (meta.get("stops") or [])),
            "packageChangedSinceRender": None if at_render is None else at_render != current_sha,
            # Street-follow renders before bf0a51f drew the long 3D Tiles credit on one line: garbled where the
            # 360's four copies overlap, cut off at the flat cut's right edge. Later renders wrap it.
            **({"notes": ["The Google 3D Tiles credit caption is garbled (360: overlapping copies) or cut off (flat: right "
                          "edge) in this render; fixed in bf0a51f for any future render."]}
               if fname.startswith("street-follow") and not meta.get("captionsWrapped") else {}),
        }
    # Where each stop's dwell picture comes from, as the journey film (dash-cam) rendered it.
    lead = next((d / name / f"{trailer}.json" for d in RENDER_DIRS if (d / name / f"{trailer}.json").exists()),
                RENDER_DIRS[0] / name / f"{trailer}.json")
    rendered = json.loads(lead.read_text(encoding="utf-8")).get("stops") or [] if lead.exists() else []
    for i, st in enumerate(stops):
        r = rendered[i] if i < len(rendered) else {}
        st["dwellSource"] = r.get("dwellSource") or ("street-view" if not st["unfilmed"] else None)
        if r.get("card"):
            st["card"] = r["card"]
    journey = {
        "format": "journey/1", "publishedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "route": {"title": rail["title"], "slug": rail["slug"], "lengthM": rail["samples"][-1]["s"], "stops": len(stops)},
        "stops": stops, "package": {"name": name, "sha1": current_sha, "panos": len(pkg["panos"])},
        "files": files, "credits": CREDITS, "attribution": pkg.get("attribution"),
        "msfs": sorted(x.name for x in out.glob("camera-msfs.*")) + (["narration.m4a"] if (out / "narration.m4a").exists() else [])
        or None,
        "license": pkg.get("license"),
    }
    (out / "journey.json").write_text(json.dumps(journey, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "README.txt").write_text(_readme(journey), encoding="utf-8")
    return {"folder": out.as_posix(), "files": sorted(x.name for x in out.iterdir()),
            "videos": {k: {"bytes": v["bytes"], "durationS": v["durationS"], "placedAs": v["placedAs"],
                           "dwellPanosApplied": v["dwellPanosApplied"],
                           "packageChangedSinceRender": v["packageChangedSinceRender"]} for k, v in files.items()}}


def _readme(j: dict) -> str:
    r = j["route"]
    lines = [r["title"], "=" * len(r["title"]), "",
             f"{r['lengthM'] / 1000:.1f} km, {r['stops']} stops. Published {j['publishedAt'][:10]}.", "",
             "PRIVATE: these videos are made from Google Street View imagery captured for the owner's personal,",
             "private use. Do not share, upload or publish them.", "", "Files", "-----"]
    desc = {"trailer10-flat.mp4": "The journey (dash-cam): Street View at each stop for its narration, joined by the route\n"
                                  "  as a quick cut from panorama to panorama (12 a second, slowing to 5 into each stop),\n"
                                  "  facing down the road with a light motion blur. Flat 1080p, plays anywhere.",
            "trailer10-flat-noinlay.mp4": "The same journey without the map in the corner.",
            "trailer10-flat-proxy.mp4": "The dash-cam as it was before Nov 4, 2026 (10x walking speed, warped between\n"
                                        "  panoramas), kept for comparison.",
            "full-1x-flat.mp4": "Optional: the whole walk at walking pace (3 m/s) on Street View, slowing into each stop\n"
                                "  for its narration. Flat 1080p: the camera looks ahead and turns to each stop.",
            "full-1x-360.mp4": "Optional: the Street View walk as a 360 video. You choose where to look.",
            "street-follow-flat.mp4": "Experimental (street-follow): the camera follows the street through Google's 3D city\n"
                                      "  between stops and steps into Street View at each stop. Flat 1080p.",
            "street-follow-360.mp4": "Experimental (street-follow) as a 360 video."}
    for f, v in j["files"].items():
        dur = f"{v['durationS'] / 60:.1f} min" if v.get("durationS") else "?"
        lines += [f"{f}  ({dur}, {v['bytes'] / 1e6:.0f} MB)", "  " + desc.get(f, "")]
        for note in v.get("notes") or []:
            lines.append(f"  ({note})")
        if not v.get("dwellPanosApplied"):
            lines.append("  (Rendered before the stop panoramas below were chosen: its stops show the nearest panorama.)")
    for f in desc:
        if f not in j["files"] and f not in ("trailer10-flat-proxy.mp4", "trailer10-flat-noinlay.mp4"):
            lines += [f"{f}  (not rendered yet)", "  " + desc[f]]
    lines += ["journey.json", "  Route, stops (which Street View panorama each stop shows, its date and credit),",
              "  and for each video its timeline, render settings and the package it was made from."]
    if j.get("msfs"):
        lines += ["camera-msfs.json, camera-msfs.csv, narration.m4a, *.studio.json",
                  "  Inputs for the Microsoft Flight Simulator bird's-eye film and Earth Studio: the camera path along",
                  "  the route (120 m up), the stops and the narration on the same clock. No Google imagery."]
    lines += ["",
              "Playing the 360 video", "---------------------",
              "VLC: open the file, then drag with the mouse (or use the arrow keys) to look around; scroll to zoom.",
              "Windows Movies & TV: drag to look around.",
              "The file carries standard 360 (Spherical Video V1) metadata, so other 360 players recognise it too.",
              "Playback speed is yours: the video runs at trip speed, so speed it up or slow it down in the player.", "",
              "Stops", "-----"]
    for s in j["stops"]:
        dp = s.get("dwellPano") or {}
        card = s.get("card") or {}
        if s.get("dwellSource") == "story-card":
            note = ("story card: photo " + card.get("credit", "")) if card.get("kind") == "photo" else "story card: route map"
        elif s["unfilmed"]:
            note = "no Street View sees it: shown from the nearest point of the route"
        else:
            note = f"Street View {dp.get('date') or ''}"
        lines.append(f"- {s['title']} ({note})")
    lines += ["", "Credits", "-------", *j["credits"], ""]
    return "\n".join(lines)
