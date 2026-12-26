"""Journey engine CLI.

    .venv\\Scripts\\python -m engine plan --from "Penn Station, Baltimore" --to "Fort McHenry" \\
        --mode foot --model scenic-walk --theme historic

Writes rails/<slug>.json plus .geojson, .kml and a .map.html review page.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None) -> int:
    # Windows consoles and redirects default to cp1252; Rails and stories are UTF-8.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="plan a Rail between two places")
    p.add_argument("--from", dest="origin", required=True)
    p.add_argument("--to", dest="destination", required=True)
    p.add_argument("--mode", choices=["foot", "bike"], default="foot")
    p.add_argument("--model", default=None, help="custom model in router/models (scenic-walk, easy-walk, scenic-ride)")
    p.add_argument("--theme", default=None, help="historic, waterfront, architecture, industry")
    p.add_argument("--stops", type=int, default=5)
    p.add_argument("--max-detour", type=float, default=None, help="percent over the shortest route")
    p.add_argument("--slug", default=None)
    p.add_argument("--prefer-imagery", type=float, nargs="?", const=1.0, default=0.0,
                   help="0 to 1: boost edges along Mapillary sequences (default off; bare flag = 1)")
    p.add_argument("--index", action="store_true", help="run the imagery index on the new Rail")
    p.add_argument("--out", default=str(ROOT / "rails"))
    sub.add_parser("extract-osm", help="rebuild data/osm/baltimore-scenic.geojson from the PBF")
    m = sub.add_parser("map", help="redraw rails/<slug>.map.html from the last plan of that slug")
    m.add_argument("slug")
    m.add_argument("--out", default=str(ROOT / "rails"))
    ix = sub.add_parser("index", help="add Mapillary imagery (and Street View gap metadata) to rails/<slug>.json")
    ix.add_argument("slug")
    ix.add_argument("--out", default=str(ROOT / "rails"))
    it = sub.add_parser("intent", help='plan from a sentence, e.g. "a scenic walk from Penn Station to Fort McHenry"')
    it.add_argument("sentence")
    it.add_argument("--parser", choices=["auto", "model", "rules"], default="auto")
    it.add_argument("--no-index", action="store_true", help="skip the imagery index")
    it.add_argument("--request-only", action="store_true", help="print the validated request and stop")
    it.add_argument("--out", default=str(ROOT / "rails"))
    so = sub.add_parser("studio", help="write rails/<slug>.studio.json, a synthetic Earth Studio camera export along the Rail")
    so.add_argument("slug")
    so.add_argument("--height", type=float, default=250.0)
    so.add_argument("--back", type=float, default=300.0)
    so.add_argument("--fps", type=int, default=30)
    so.add_argument("--seconds", type=float, default=40.0)
    so.add_argument("--out", default=str(ROOT / "rails"))
    pk = sub.add_parser("package", help="build data/packages/<name>: the Rail plus equirectangular panoramas for offline playback")
    pk.add_argument("slug")
    pk.add_argument("--provider", default="mapillary", choices=["mapillary", "streetview"])
    pk.add_argument("--original", action="store_true", help="full-resolution images instead of 2048 px")
    pk.add_argument("--name", default=None)
    pk.add_argument("--base", default=None,
                    help="streetview: a new --name package starts from this package (left unchanged), for a side-by-side")
    pk.add_argument("--dry-run", action="store_true", help="streetview: print the selection and dwell panos, capture nothing")
    pk.add_argument("--story-cards", action="store_true",
                    help="streetview: only fetch the stops' story cards into the existing package (engine/storycard.py)")
    pk.add_argument("--refresh", action="store_true",
                    help="streetview: ask Google's metadata again (no cache); keep captured panos, capture only what is missing")
    pk.add_argument("--passes", action="store_true",
                    help="streetview: one capture pass per stretch between stops (links graph; metadata only)")
    pk.add_argument("--spacing", type=float, default=None,
                    help="streetview: a sparse tour, one pano every SPACING m plus each stop's dwell pick (engine/tourreview.py)")
    pk.add_argument("--stops", action="store_true",
                    help="streetview: a drone-led tour, panos only at the stops (and the route's ends), Mapillary "
                         "between them where it exists (engine/package.py stops_select, mapillary_fill)")
    pk.add_argument("--mapillary-count", action="store_true",
                    help="free and read-only: count the Mapillary 360 images within 15 m of the route, and what a "
                         "drone-led tour would take between its stops; builds nothing (--rail for a Rail file elsewhere)")
    pk.add_argument("--rail", default=None, help="--mapillary-count: a Rail JSON file instead of rails/<slug>.json")
    pk.add_argument("--pools", action="store_true",
                    help="streetview: share the capture across Google's free pools (dynamic, tiles, static; "
                         "engine/svpools.py); exit 3 when panos are left for the pools to reopen")
    pk.add_argument("--runs", action="store_true", default=None,
                    help="streetview: stay on one capture run as long as possible (engine/runpick.py; default off, or JE_PANO_RULE=runs)")
    pk.add_argument("--newer", action="store_true",
                    help="streetview: with --refresh, re-probe every Google sample and adopt newer imagery (costs loads)")
    bk = sub.add_parser("bake360", help="plan (and with --run, render) a 360 MP4 from a pano package; playback rate is trip speed")
    bk.add_argument("name")
    bk.add_argument("--speed", type=float, default=3.0)
    bk.add_argument("--fps", type=int, default=30)
    bk.add_argument("--size", default=None)
    bk.add_argument("--run", action="store_true", help="run ffmpeg (needs ffmpeg and google/spatial-media)")
    rd = sub.add_parser("render", help="phase 8 bake: 360 MP4 and flat 16:9 cut along the timeline, with narration and titles")
    rd.add_argument("name")
    rd.add_argument("--mode", default="street", choices=["street", "street-follow", "air", "hybrid"],
                    help="street: panoramas only (default; with --hyperlapse 10 it is the dash-cam journey); "
                         "street-follow: experimental, Google 3D Tiles mesh between stops (hybrid is its old name); air: mesh only")
    rd.add_argument("--transition", default="proxy", choices=["fade", "proxy", "depth"], help="street mode: between panoramas")
    rd.add_argument("--height", type=float, default=None, help="street-follow and air: camera height above the mesh ground, m")
    rd.add_argument("--cruise", type=float, default=3.0, help="cruise speed, m/s")
    rd.add_argument("--dwell", type=float, default=8.0, help="minimum seconds at each stop")
    rd.add_argument("--accel", type=float, default=None,
                    help="msfs export: speed-up and slow-in, m/s^2 (default timeline.ACCEL 0.6; tours pass timeline.drone_accel)")
    rd.add_argument("--fps", type=int, default=30)
    rd.add_argument("--t0", type=float, default=None, help="render only from this timeline second")
    rd.add_argument("--t1", type=float, default=None)
    rd.add_argument("--no-360", action="store_true")
    rd.add_argument("--no-flat", action="store_true")
    rd.add_argument("--no-audio", action="store_true")
    rd.add_argument("--size360", type=int, default=4096, help="360 width (height is half)")
    rd.add_argument("--out-name", default=None)
    rd.add_argument("--hyperlapse", type=float, default=None, help="cruise at K x walking speed with a look-at gaze (the dash-cam before Nov 4, 2026)")
    rd.add_argument("--connector", action="store_true",
                    help="street mode: the dash-cam connector (hard cuts pano to pano, link heading, depth blur; engine/connector.py)")
    rd.add_argument("--rate", type=float, default=None, help="connector: panos a second at full speed (default 12; eases to 5 at stops)")
    rd.add_argument("--blur", type=float, default=None, help="connector: depth motion blur as a fraction of the pano gap (default 0.05; 0 = none)")
    rd.add_argument("--inlay", action="store_true", help="flat cut: the inlay map of the whole route with the current position (engine/inlay.py)")
    rd.add_argument("--inlay-width", type=float, default=None, help="inlay width as a fraction of the frame width (default 0.2)")
    rd.add_argument("--inlay-corner", choices=["br", "bl", "tr", "tl"], default=None, help="inlay corner (default br)")
    rd.add_argument("--publish", action="store_true",
                    help="assemble data/journeys/<slug>/ from existing renders (no rendering)")
    rd.add_argument("--from-trailer", default=None,
                    help="render tag used as trailer10-flat.mp4 (the dash-cam journey; default connector-inlay if rendered, else connector)")
    rd.add_argument("--from-noinlay", default="connector",
                    help="render tag kept as trailer10-flat-noinlay.mp4 (the journey without the inlay map)")
    rd.add_argument("--from-proxy", default="trailer10",
                    help="render tag kept as trailer10-flat-proxy.mp4 (the 10x proxy hyperlapse, for comparison)")
    rd.add_argument("--from-full", default="full1x", help="render tag used as full-1x-flat.mp4 / full-1x-360.mp4")
    rd.add_argument("--export", choices=["msfs", "msfs-chase", "msfs-ladder", "msfs-bridge"], default=None,
                    help="msfs: write the bird's-eye camera path, narration and Earth Studio export to data/journeys/<slug>/; "
                         "msfs-chase: the oblique chase camera trailing the tourer on the same clock (camera-msfs-chase.*); "
                         "msfs-ladder: six short height and pitch passes over s 1100-1200 to choose it by eye (camera-msfs-ladder.*); "
                         "msfs-bridge: the godseye bridge's path file (<stem>.bridge.json) from a camera path (--from)")
    rd.add_argument("--expect-min", type=float, default=None,
                    help="msfs-bridge: the review's flight estimate, minutes; a path under half or over twice it is refused")
    rd.add_argument("--from", dest="bridge_from", default="camera-msfs-chase-v2.json",
                    help="msfs-bridge: the camera path in the journey folder to convert")
    rd.add_argument("--s-range", default=None, metavar="A,B",
                    help="msfs-bridge: only where the tourer is between route s A and B (a short check flight; "
                         "<stem>.sA-B.bridge.json, no duration check)")
    rd.add_argument("--pitch", type=float, default=-40.0,
                    help="msfs-chase: fixed oblique pitch, degrees, -25 to -50 (never steeper)")
    rd.add_argument("--chase-version", type=int, choices=[1, 2], default=1,
                    help="msfs-chase: 1 the fixed chase (camera-msfs-chase.*); 2 the line-of-sight chase on Re:Earth ground "
                         "(camera-msfs-chase-v2.*, chase-v2-report.json, chase-v2-plot.png; engine/chase_v2.py; "
                         "--pitch/--height-agl are its base -30 / 90)")
    rd.add_argument("--height-agl", type=float, default=90.0,
                    help="msfs-chase: camera height above the tourer's ground, m (the trailing distance follows from the pitch)")
    rd.add_argument("--msfs-pitch", type=float, default=-30.0, help="msfs export: cruise pitch, degrees (negative looks down)")
    rd.add_argument("--from-street-follow", "--from-hybrid", dest="from_street_follow", default="street-follow",
                    help="render tag used as street-follow-flat.mp4 / street-follow-360.mp4 (falls back to tag hybrid)")
    rd.add_argument("--from-street-follow-360", dest="from_street_follow_360", default=None,
                    help="render tag used as street-follow-360.mp4 when the 360 was rendered under its own tag")
    jy = sub.add_parser("journey", help='sentence -> plan -> Street View package -> renders -> data/journeys/<slug>/')
    jy.add_argument("sentence")
    jy.add_argument("--dry-run", action="store_true", help="plan and estimate (loads, render time, budget); capture and render nothing")
    jy.add_argument("--detach", action="store_true", help="run as a detached process logging to data/journey-runs/<id>/run.log")
    jy.add_argument("--with-1x", action="store_true", help="also render the 1x street walk (CPU)")
    jy.add_argument("--street-follow", action="store_true", help="also render the experimental street-follow mesh mode (GPU)")
    jy.add_argument("--no-360", action="store_true", help="street-follow: flat cut only")
    jy.add_argument("--rate", type=float, default=None, help="dash-cam connector: panos a second at full speed (default 12)")
    jy.add_argument("--no-inlay", action="store_true", help="dash-cam: the plain film, without the inlay map of the route (engine/inlay.py)")
    args = ap.parse_args(argv)

    if args.cmd == "journey":
        from .journey import main as journey_main
        return journey_main(args.sentence, dry_run=args.dry_run, do_360=not args.no_360, with_1x=args.with_1x,
                            street_follow=args.street_follow, detach=args.detach, rate=args.rate, inlay=not args.no_inlay)

    if args.cmd == "render" and args.export == "msfs-chase" and args.chase_version == 2:
        from .chase_v2 import export_chase_v2
        print(json.dumps(export_chase_v2(args.name), indent=1))
        return 0

    if args.cmd == "render" and args.export == "msfs-chase":
        from .msfs import export_chase
        print(json.dumps(export_chase(args.name, height=args.height_agl, pitch=args.pitch, cruise=args.cruise,
                                      dwell=args.dwell, fps=args.fps), indent=1))
        return 0

    if args.cmd == "render" and args.export == "msfs-bridge":
        from .msfs import export_bridge
        rng = tuple(float(x) for x in args.s_range.split(",")) if args.s_range else None
        print(json.dumps(export_bridge(args.name, args.bridge_from, expect_min=args.expect_min, s_range=rng), indent=1))
        return 0

    if args.cmd == "render" and args.export == "msfs-ladder":
        from .msfs import export_ladder
        print(json.dumps(export_ladder(args.name, fps=args.fps), indent=1))
        return 0

    if args.cmd == "render" and args.export == "msfs":
        from .msfs import HEIGHT_M, export
        print(json.dumps(export(args.name, height=args.height or HEIGHT_M, pitch=args.msfs_pitch, cruise=args.cruise,
                                dwell=args.dwell, fps=args.fps, audio=not args.no_audio, accel=args.accel), indent=1))
        return 0

    if args.cmd == "render" and args.publish:
        from .publish import publish
        print(json.dumps(publish(args.name, trailer=args.from_trailer, full=args.from_full, street_follow=args.from_street_follow,
                                 street_follow_360=args.from_street_follow_360,
                                 proxy=args.from_proxy, noinlay=args.from_noinlay), indent=1))
        return 0

    if args.cmd == "render":
        from . import locks
        from .render import render
        if args.mode in ("street-follow", "hybrid", "air"):
            # GPU jobs take data/locks/gpu.lock (engine/locks.py); a busy GPU stops here.
            try:
                locks.acquire(os.environ.get("JE_WORKER", "cli"), f"{args.mode} render {args.name}")
            except locks.GpuBusy as e:
                print(f"GPU busy: {e}", file=sys.stderr)
                return 3
        try:
            r = render(args.name, mode=args.mode, height=args.height, transition=args.transition, cruise=args.cruise, dwell=args.dwell, fps=args.fps, t0=args.t0,
                   t1=args.t1, do_360=not args.no_360, do_flat=not args.no_flat, out_name=args.out_name,
                   size360=args.size360, audio=not args.no_audio, hyperlapse=args.hyperlapse,
                   connector=args.connector, rate=args.rate, blur=args.blur,
                   inlay={k: v for k, v in (("width", args.inlay_width), ("corner", args.inlay_corner)) if v is not None}
                   if args.inlay else None)
        finally:
            locks.release()
        print(json.dumps(r, indent=1))
        return 0

    if args.cmd == "bake360":
        from . import bake360
        p = bake360.plan(args.name, args.speed, args.fps, args.size)
        path = bake360.write_plan(p)
        print(json.dumps({k: p[k] for k in ("package", "speedMps", "size", "panos", "batches", "durationS", "gapCapped", "final")} | {"plan": str(path)}, indent=1))
        if args.run:
            bake360.run(p)
        return 0

    if args.cmd == "package" and args.mapillary_count:
        rail_f = Path(args.rail) if args.rail else ROOT / "rails" / f"{args.slug}.json"
        rail = json.loads(rail_f.read_text(encoding="utf-8"))
        if rail.get("metricCrs"):  # before the engine's projection is first loaded
            os.environ.setdefault("JE_METRIC_CRS", rail["metricCrs"])
        from .package import mapillary_count
        print(json.dumps(mapillary_count(rail), indent=1))
        return 0

    if args.cmd == "package" and args.story_cards:
        from .storycard import ensure
        print(json.dumps(ensure(args.name or f"{args.slug}-streetview"), indent=1, ensure_ascii=False))
        return 0

    if args.cmd == "package":
        from .package import build
        from .svpools import PoolsExhausted
        try:
            r = build(args.slug, args.provider, args.original, args.name, args.dry_run, args.refresh, args.newer,
                      args.passes, args.base, args.runs, spacing_m=args.spacing, pools=args.pools,
                      stops_only=args.stops)
        except PoolsExhausted as e:
            print(f"[package] pools: {e}", flush=True)
            return 3
        print(json.dumps(r, indent=1, ensure_ascii=False) if isinstance(r, dict) else r)
        return 0

    if args.cmd == "studio":
        from .studio import run as run_studio
        print(run_studio(args.slug, Path(args.out), height=args.height, back=args.back, fps=args.fps, seconds=args.seconds))
        return 0

    if args.cmd == "intent":
        from . import intent
        try:
            if args.request_only:
                req, used = intent.parse(args.sentence, args.parser)
                print(json.dumps({"parser": used, "request": req}, indent=1))
                return 0
            print(json.dumps(intent.run(args.sentence, Path(args.out), not args.no_index, args.parser), indent=1, ensure_ascii=False))
        except intent.IntentError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "index":
        from .imagery import run
        report = run(args.slug, Path(args.out))
        print(json.dumps({k: report[k] for k in ("coverage", "sequences", "geometryField", "streetView")}, indent=1))
        return 0

    if args.cmd == "extract-osm":
        from .osm_extract import extract
        extract()
        return 0

    if args.cmd == "map":
        from .export import redraw_map
        print(redraw_map(args.slug, Path(args.out)))
        return 0

    from .export import write_all
    from .planner import plan
    from .router import RouterError
    try:
        rail = plan(args.origin, args.destination, args.mode, args.model, args.theme, args.stops,
                    args.max_detour, args.slug, prefer_imagery=max(0.0, min(1.0, args.prefer_imagery)))
    except (RouterError, LookupError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    paths = write_all(rail, Path(args.out))
    if args.index:
        from .imagery import run as run_index
        rail["imagery"] = run_index(rail["slug"], Path(args.out))
    summary = {"rail": str(paths["rail"]), **{k: str(v) for k, v in paths.items() if k != "rail"},
               "lengthM": rail["stats"]["lengthM"], "detourPct": rail["stats"]["detourPct"],
               "scenicSharePct": rail["stats"]["scenicSharePct"], "why": rail["stats"].get("why"),
               "stops": [s["title"] for s in rail["stops"]]}
    if rail.get("imagery"):
        summary["coverage"] = rail["imagery"]["coverage"]
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
