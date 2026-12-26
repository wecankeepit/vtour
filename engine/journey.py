"""One sentence to finished journey videos: plan -> Rail -> Street View package -> renders -> journey folder.

    .venv\\Scripts\\python -m engine journey "<sentence>" [--dry-run] [--detach] [--rate 12] [--no-inlay] [--with-1x] [--street-follow [--no-360]]

Steps, each skipped when its output already exists, so a rerun resumes:

1. plan     sentence -> request (engine/intent.py) -> Rail with stops, imagery index
            and the free Street View metadata probes (rails/<slug>.json).
            Needs GraphHopper on 8989; started with a 3 GB heap when it is down.
2. estimate the package's distinct panos and the Dynamic Street View loads still
            to be spent (package dry run: panos not yet captured), render time
            per mode from measured rates, and this month's loads (engine/budget.py).
3. capture  Street View package (engine/package.py, including the dwell picks).
            Stops first if this month would pass budget.STOP_AT loads.
            Needs the player on 4174 (the capture page).
4. render   the dash-cam journey (default, CPU): Street View dwells at the stops
            joined by the connector (render tag connector, engine/connector.py): hard
            cuts pano to pano at --rate panos a second (default 12, easing to 5 at the
            stops), facing the road's own direction (Street View links, fetched free
            into the package as links.json), with a light depth motion blur, and since
            Nov 5, 2026 the inlay map of the whole route with the moving position
            (engine/inlay.py, render tag connector-inlay; --no-inlay renders the plain
            film, tag connector). Until Nov 4, 2026 it was the 10x proxy-warped
            hyperlapse (render tag trailer10).
            --with-1x adds the 1x street walk (CPU). --street-follow adds the
            experimental mesh mode (GPU, under the lock in engine/locks.py; if
            another job holds the GPU the run stops there and a rerun picks it up).
5. publish  data/journeys/<slug>/ (engine/publish.py).

--dry-run runs 1 and 2 only: it captures nothing and renders nothing (the plan
makes Nominatim, GraphHopper, Mapillary and free Street View metadata requests).
Every run appends to data/journey-runs/<id>/journey-log.jsonl and keeps its
state in state.json; --detach relaunches the run as a detached process logging
to run.log there, so it survives the session that started it.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "data" / "journey-runs"
RAILS = ROOT / "rails"
TRAILER_K = 10.0
# Measured render seconds per second of video (Mount Vernon, Oct 30, 2026).
RATE = {"street-follow-flat": 3576.2 / 654.2,  # worker2 gate9 (as "hybrid"): GPU mesh frames + panoramas, flat
        "street-1x-flat": 1364.3 / 619.1,   # CPU, proxy warp
        "trailer10-flat": 745.1 / 418.4,    # CPU, 10x hyperlapse (Penn, the slowest of three)
        "connector-flat": 3.0}              # CPU, connector v1, frames only (Nov 4, 2026: Mount Vernon 909 s for 124 s
                                            # with depth cached); per pano add ~50 s depth + ~10 s blur (CONNECTOR_PANO_S)
CONNECTOR_PANO_S = 60.0
FOLLOW_360_FACTOR = 2.0                     # not yet measured: a guess, reported as one


class Stop(Exception):
    """A guard stopped the run (budget, GPU); the state is kept for a rerun."""


def _port_open(port: int) -> bool:
    # Vite listens on [::1] only, GraphHopper on IPv4: try both loopbacks.
    for family, host in ((socket.AF_INET6, "::1"), (socket.AF_INET, "127.0.0.1")):
        with socket.socket(family) as s:
            s.settimeout(0.5)
            if s.connect_ex((host, port)) == 0:
                return True
    return False


class Run:
    def __init__(self, sentence: str):
        self.sentence = " ".join(sentence.split())
        self.id = hashlib.sha1(self.sentence.lower().encode()).hexdigest()[:10]
        self.dir = RUNS / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_f = self.dir / "state.json"
        self.state = json.loads(self.state_f.read_text(encoding="utf-8")) if self.state_f.exists() else \
            {"sentence": self.sentence, "steps": {}}

    def log(self, event: str, **kw):
        rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **kw}
        with open(self.dir / "journey-log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[journey] {event} {json.dumps(kw, ensure_ascii=False)[:300] if kw else ''}", file=sys.stderr, flush=True)

    def done(self, step: str, **result):
        self.state["steps"][step] = {"status": "done", "t": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
        self.state_f.write_text(json.dumps(self.state, indent=1, ensure_ascii=False), encoding="utf-8")
        self.log(f"{step} done", **{k: v for k, v in result.items() if k != "estimate"})


def ensure_graphhopper(run: Run, wait_s: int = 300):
    if _port_open(8989):
        return
    run.log("starting GraphHopper", heap="3g")
    router = ROOT / "router"
    with open(router / "logs" / "journey-graphhopper.log", "ab") as out:
        subprocess.Popen(["java", "-Xmx3g", "-jar", "graphhopper-web-11.1.jar", "server", "config.yml"], cwd=router,
                         stdout=out, stderr=subprocess.STDOUT,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    for _ in range(wait_s):
        if _port_open(8989):
            return
        time.sleep(1)
    raise Stop("GraphHopper did not come up on 8989 (router\\logs\\journey-graphhopper.log)")


def ensure_player(run: Run, wait_s: int = 60):
    if _port_open(4174):
        return
    run.log("starting the player on 4174")
    player = ROOT / "player"
    with open(ROOT / "qa" / "player-dev.log", "ab") as out:
        subprocess.Popen(["node", "node_modules/vite/bin/vite.js"], cwd=player, stdout=out, stderr=subprocess.STDOUT,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    for _ in range(wait_s):
        if _port_open(4174):
            return
        time.sleep(1)
    raise Stop("the player did not come up on 4174")


def step_plan(run: Run) -> str:
    st = run.state["steps"].get("plan")
    if st and (RAILS / f"{st['slug']}.json").exists():
        return st["slug"]
    from .intent import run as plan_sentence
    ensure_graphhopper(run)
    run.log("plan", sentence=run.sentence)
    r = plan_sentence(run.sentence, RAILS, index=True)
    run.done("plan", slug=r["slug"], parser=r["parser"], request=r["request"], why=r.get("why"))
    return r["slug"]


def step_estimate(run: Run, slug: str) -> dict:
    from . import audio as AU
    from . import timeline as TL
    from .budget import month_to_date
    from .package import build
    rail = json.loads((RAILS / f"{slug}.json").read_text(encoding="utf-8"))
    dry = build(slug, provider="streetview", dry_run=True)
    need = dry["vsPackage"]["needCapture"]
    pano_s = sorted(p["firstS"] for p in dry["panos"])
    narr = AU.narrate_stops(rail)  # local SAPI voice, cached
    nar = {i: n["seconds"] for i, n in narr.items()}
    full = TL.build(rail, pano_s, narration_s=nar).duration_s
    trailer = TL.build_connector(rail, pano_s, [0.0] * len(pano_s), narration_s=nar).duration_s
    budget = month_to_date()
    stats = rail.get("stats", {})
    est = {
        "route": {"title": rail["title"], "slug": slug, "km": round(rail["samples"][-1]["s"] / 1000, 2),
                  "why": stats.get("why"),
                  "stops": [{"title": s.get("title"), "s": round(s["s"]), "source": s.get("source"),
                             "sourceUrl": s.get("sourceUrl")} for s in rail.get("stops", [])]},
        "imagery": {k: rail.get("imagery", {}).get("coverage", {}).get(k) for k in ("mapillaryM", "streetViewGoogleM",
                                                                                 "streetViewContributorM", "uncoveredM")},
        "panos": {"distinct": dry["selected"], "alreadyCaptured": dry["selected"] - len(need), "toCapture": len(need),
                  "metadataProbes": dry["metadataProbes"]},
        "loads": {"estimate": len(need), "monthToDate": budget["loads"], "after": budget["loads"] + len(need),
                  "free": budget["free"], "stopAt": budget["stopAt"]},
        "videoS": {"dashcam": round(trailer, 1), "full1x": round(full, 1)},
        "renderEstimateS": {"dashcam-flat (default)": round(trailer * RATE["connector-flat"] + CONNECTOR_PANO_S * len(pano_s)),
                            "street-1x-flat (--with-1x)": round(full * RATE["street-1x-flat"]),
                            "street-follow-flat (--street-follow, experimental)": round(full * RATE["street-follow-flat"]),
                            "street-follow-360 (guess)": round(full * RATE["street-follow-flat"] * FOLLOW_360_FACTOR)},
        "narrationS": {rail["stops"][i]["title"]: round(v, 1) for i, v in nar.items()},
    }
    run.done("estimate", estimate=est)
    return est


def step_capture(run: Run, slug: str, est: dict) -> str:
    from .budget import STOP_AT, month_to_date
    from .package import PACKAGES, build
    name = f"{slug}-streetview"
    st = run.state["steps"].get("capture")
    if st and (PACKAGES / name / "package.json").exists():
        return name
    mtd = month_to_date()["loads"]
    if est["loads"]["estimate"] and mtd + est["loads"]["estimate"] > STOP_AT:
        raise Stop(f"capture would take this month to {mtd + est['loads']['estimate']} loads (stop at {STOP_AT})")
    ensure_player(run)
    run.log("capture", toCapture=est["loads"]["estimate"], monthToDate=mtd)
    build(slug, provider="streetview")
    run.done("capture", package=name, monthToDateAfter=month_to_date()["loads"])
    return name


def step_render(run: Run, name: str, with_1x: bool, street_follow: bool, do_360: bool, rate: float | None = None,
                inlay: bool = True):
    """Dash-cam (CPU) first, with the inlay map unless inlay is False, then the 1x street walk if
    asked, then street-follow under the GPU lock if asked."""
    from . import locks
    from .connector import fetch_links
    from .package import PACKAGES
    from .render import RENDERS, render
    out = RENDERS / name
    os.environ["JOURNEY_NO_GPU"] = "1"
    if not (PACKAGES / name / "links.json").exists():
        ensure_player(run)
        run.log("links (StreetViewService by pano id, not billed)")
        run.done("links", **fetch_links(PACKAGES / name))
    tag = dashcam_tag(inlay)
    if not (out / f"{tag}.json").exists():
        run.log(f"render dashcam ({tag})", rate=rate)
        r = render(name, mode="street", connector=True, rate=rate, do_360=False, out_name=tag, inlay={} if inlay else None)
        run.done("render-dashcam", tag=tag, renderS=r.get("renderS"), outputs=r.get("outputs"))
    if with_1x and not (out / "full1x.json").exists():
        run.log("render full1x")
        r = render(name, mode="street", transition="proxy", do_360=False, out_name="full1x")
        run.done("render-full1x", renderS=r.get("renderS"), outputs=r.get("outputs"))
    if street_follow and not ((out / "street-follow.json").exists() or (out / "hybrid.json").exists()):
        try:
            locks.acquire(f"journey {run.id}", f"street-follow render {name}")
        except locks.GpuBusy as e:
            raise Stop(f"{e}; rerun the same command when the GPU is free (finished steps are skipped)") from None
        try:
            os.environ.pop("JOURNEY_NO_GPU", None)
            run.log("render street-follow", do360=do_360)
            r = render(name, mode="street-follow", do_360=do_360, out_name="street-follow")
        finally:
            locks.release()
        run.done("render-street-follow", renderS=r.get("renderS"), outputs=r.get("outputs"))


def dashcam_tag(inlay: bool = True) -> str:
    """The dash-cam journey's render tag: with the inlay map (the rule since Nov 5, 2026) or plain."""
    return "connector-inlay" if inlay else "connector"


def step_publish(run: Run, name: str, inlay: bool = True):
    from .publish import publish
    r = publish(name, trailer=dashcam_tag(inlay))
    run.done("publish", folder=r["folder"], files=r["files"])
    return r


def report(est: dict) -> str:
    r, p, ld, v, rt = est["route"], est["panos"], est["loads"], est["videoS"], est["renderEstimateS"]
    lines = [f"{r['title']}: {r['km']} km, {len(r['stops'])} stops ({r['slug']})"]
    if r.get("why"):
        lines.append(f"  why: {r['why']}")
    for s in r["stops"]:
        lines.append(f"  - {s['title']} at {s['s']} m ({s.get('source') or '?'})")
    lines += [f"Street View: {p['distinct']} distinct panos, {p['alreadyCaptured']} already captured, "
              f"{p['toCapture']} to capture ({p['metadataProbes']} free metadata probes)",
              f"Loads: about {ld['estimate']} Dynamic Street View loads. This month {ld['monthToDate']} of {ld['free']} "
              f"-> {ld['after']} after capture (the run stops above {ld['stopAt']})",
              f"Videos: dash-cam journey {v['dashcam'] / 60:.1f} min (1x street walk {v['full1x'] / 60:.1f} min)",
              "Render estimate: " + ", ".join(f"{k} {s / 60:.0f} min" for k, s in rt.items())]
    return "\n".join(lines)


def main(sentence: str, dry_run: bool = False, do_360: bool = True, with_1x: bool = False, street_follow: bool = False,
         detach: bool = False, rate: float | None = None, inlay: bool = True) -> int:
    if detach:
        run = Run(sentence)
        args = [sys.executable, "-u", "-m", "engine", "journey", sentence] + (["--dry-run"] if dry_run else []) + \
            ([] if do_360 else ["--no-360"]) + (["--with-1x"] if with_1x else []) + (["--street-follow"] if street_follow else []) + \
            (["--rate", str(rate)] if rate else []) + ([] if inlay else ["--no-inlay"])
        with open(run.dir / "run.log", "ab") as out:
            p = subprocess.Popen(args, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                 | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        print(json.dumps({"detached": p.pid, "run": run.dir.as_posix(), "log": (run.dir / "run.log").as_posix()}))
        return 0
    run = Run(sentence)
    run.log("start", dryRun=dry_run, id=run.id)
    try:
        slug = step_plan(run)
        est = step_estimate(run, slug)
        print(report(est))
        if dry_run:
            print(json.dumps(est, indent=1, ensure_ascii=False))
            run.log("dry run: stopped before capture")
            return 0
        name = step_capture(run, slug, est)
        step_render(run, name, with_1x, street_follow, do_360, rate, inlay)
        r = step_publish(run, name, inlay)
        print(json.dumps(r, indent=1))
        return 0
    except Stop as e:
        run.log("stopped", reason=str(e))
        print(f"[journey] stopped: {e}", file=sys.stderr)
        return 2
