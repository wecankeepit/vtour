"""Republish a tour's stop panoramas without touching its film (2026-11-19): re-pick each stop's panorama by today's
rules (engine/stop_panos.py), export only the panoramas and the manifest, and upload only those, the manifest last.
No capture (a pick not already on disk keeps the stop's old one), no narration made again (the request's own wavs),
no drone film encoded again (the drone part is not exported: its segments and track stay as they are).

    python -m engine.republish <slug> --request <tourd request id> [--data <data dir>] [--dry-run] [--inset | --speeds | --terrain | --ambient]

--speeds (2026-11-22): the speed films only (engine/webexport.speed_films from the base film kept in data/web-aside/,
never encoding the base film again): rollback set, export speeds and manifest, upload drone/speed/ and the manifest,
the manifest last. webupload refuses more than 2 GB.
--ambient (2026-11-22): the ambient place labels only (engine/ambientview.py): rollback set, export ambient (worker3's
data/ambient/<slug>.json copied in as ambient.json, ambient-view.json made when stale) and manifest, upload both and
the manifest, the manifest last.
--terrain (2026-11-22): the terrain grid only (engine/terraingrid.py): rollback set, export terrain and manifest, upload
terrain/ and the manifest, the manifest last.
--inset (2026-11-24, versioned): rollback set (the inset too, every version), a new inset version exported beside the
live one (inset-<v>/, inset-lo-<v>/, inset-<v>.json; engine/insetfiles.py) and the manifest naming it; upload those
and the manifest, the manifest last, so the live tour switches in one step; then, once the live manifest read back
names the new list, the older inset's objects are deleted (prune_remote). --limit-gb passes webupload's limit.

1. rollback: data/web/<slug>/manifest.json, panos/ and panos-lo/ copied to data/web-rollback/<slug>-<stamp>/; to roll
   back, copy them back and run `engine.webupload <slug> --only panos/,panos-lo/,manifest.json`.
2. repick: the package's stops re-picked; a pick captured elsewhere (package.stitched_jpg: the shared
   contributor-photospheres folder, another package) is copied into the package as a pano; each stop's dwellPano is
   placed on its package pano. package.json is written atomically, the old one kept as package.json.bak-<stamp>.
3. export: engine/webexport.py with only {"panos", "manifest"} and the request's narration wavs, panos/ and panos-lo/
   cleared first (webexport keeps a numbered pano already there, and an added pano renumbers those after it).
4. upload: engine/webupload.py --only panos/,panos-lo/,manifest.json (it skips objects already up with the same
   size and MD5, and sends the manifest last).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_ONLY = "panos/,panos-lo/,manifest.json"
BUCKET = "your-project-id.firebasestorage.app"  # engine/webupload.py's default
UPLOAD_SPEEDS = "drone/speed/,manifest.json"
UPLOAD_TERRAIN = "terrain/,manifest.json"
UPLOAD_AMBIENT = "ambient.json,ambient-view.json,manifest.json"


def log(m: str) -> None:
    print(f"[republish] {m}", flush=True)


def rollback_copy(web: Path, dst_root: Path, stamp: str, inset: bool = False) -> Path:
    """The live package's manifest and panoramas, copied aside; with inset (the --inset mode), the inset too, every
    version there (engine/insetfiles.py): export_inset removes the old one once the new is written, so without it the
    old inset had no way back (LA's 877-panorama inset, 2026-11-24)."""
    from . import insetfiles as IF
    dst = dst_root / f"{web.name}-{stamp}"
    dst.mkdir(parents=True, exist_ok=False)
    shutil.copy2(web / "manifest.json", dst / "manifest.json")
    for d in ("panos", "panos-lo"):
        if (web / d).is_dir():
            shutil.copytree(web / d, dst / d)
    for p in IF.paths(web) if inset else []:
        shutil.copytree(p, dst / p.name) if p.is_dir() else shutil.copy2(p, dst / p.name)
    return dst


def prune_remote(slug: str, list_name: str, keep: list[str], bucket: str = BUCKET, gcs=None, log=log,
                 kind: str = "inset") -> int:
    """After an inset publish (republish --inset, tourgen's upload): the live manifest read back, and only when it
    names the new list (list_name) are the bucket's objects of older insets deleted (any inset object outside keep).
    Returns 0, or 1 with nothing deleted."""
    from . import insetfiles as IF
    from .webupload import Gcs
    g = gcs or Gcs(bucket)
    base = f"tours/{slug}/"
    live = json.loads(g.get(base + "manifest.json"))
    named = (live.get(kind) or {}).get("file")
    if named != list_name:
        log(f"the live manifest names {named!r}, not {list_name}: the old {kind} is left in place")
        return 1
    if kind == "ground":
        from .simground import stale
        old = stale([n[len(base):] for n in g.list(base + "ground")], keep)
    else:
        old = IF.stale([n[len(base):] for n in g.list(base + "inset")], keep)
    for rel in old:
        g.delete(base + rel)
    log(f"the live manifest names {list_name}; {len(old)} objects of older {kind} files deleted")
    return 0


def pano_record(pid: str, jpg: Path, pick: dict, rail: dict) -> dict:
    """A package pano for a pick captured elsewhere: its position on the Rail, its credit, north at the centre."""
    from shapely.geometry import Point

    from .geo import to_metric
    from .package import _rail_line, rail_s
    import cv2
    line, to_s = _rail_line(rail), rail_s(rail)
    pt = Point(*to_metric(pick["lon"], pick["lat"]))
    im = cv2.imread(str(jpg))
    return {"id": pid, "file": f"panos/{pid}.jpg", "lat": pick["lat"], "lon": pick["lon"],
            "s": round(to_s(line.project(pt)), 1), "offsetM": round(line.distance(pt), 1), "centerHeading": 0.0,
            "capturedAt": pick.get("date"), "credit": pick.get("credit"), "description": None,
            "width": int(im.shape[1]), "height": int(im.shape[0]), "provider": "streetview",
            **({"contributor": True} if pick.get("contributor") else {})}


CONTRIB_LINE = "Imagery: Street View contributors' photospheres (photographer per panorama)"


def repick(pkg_dir: Path, key: str | None, stamp: str, choose_fn=None, write: bool = True) -> list[dict]:
    """Re-pick the package's stops; returns per stop {stop, before, after, added, kept}."""
    from . import stop_panos as SP
    from .package import _placed, stitched_jpg
    choose_fn = choose_fn or SP.choose
    f = pkg_dir / "package.json"
    pkg = json.loads(f.read_text(encoding="utf-8"))
    rail = pkg["rail"]
    picks = {r["stop"]: r["dwellPano"] for r in choose_fn(pkg, key, layout=pkg.get("layout"))}
    have = {p["id"]: p for p in pkg["panos"]}
    out = []
    for st in rail["stops"]:
        before = (st.get("dwellPano") or {}).get("panoId")
        pick = picks.get(st.get("id"))
        row = {"stop": st.get("title"), "before": before, "after": before, "added": False, "kept": False}
        if pick and not pick.get("indoor"):
            pid = pick["panoId"]
            if pid not in have:
                src = stitched_jpg(pid, exclude=pkg_dir.name)
                if src is None:
                    row["kept"] = True  # not captured: no capture here; the stop keeps its old pick
                    out.append(row)
                    continue
                if write:
                    (pkg_dir / "panos").mkdir(exist_ok=True)
                    shutil.copy2(src, pkg_dir / "panos" / f"{pid}.jpg")
                rec = pano_record(pid, src, pick, rail)
                pkg["panos"].append(rec)
                have[pid] = rec
                row["added"] = True
            st["dwellPano"] = _placed(pick, have[pid], st)
            row["after"] = pid
            row["lineOfSight"] = pick.get("lineOfSight")
        out.append(row)
    pkg["panos"].sort(key=lambda p: p["s"])
    if any(p.get("contributor") for p in pkg["panos"]) and CONTRIB_LINE not in pkg.get("attribution", []):
        pkg["attribution"] = pkg.get("attribution", [])[:1] + [CONTRIB_LINE] + pkg.get("attribution", [])[1:]
    if write:
        shutil.copy2(f, f.with_name(f"package.json.bak-{stamp}"))
        tmp = f.with_suffix(".part.json")
        tmp.write_text(json.dumps(pkg, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--request", required=True, help="the tourd request id (its job.json holds the narration wavs)")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--dry-run", action="store_true", help="re-pick and print; write, export and upload nothing")
    ap.add_argument("--inset", action="store_true",
                    help="the inset only (engine/webexport.export_inset from packages/<slug>-dense-streetview): no re-pick; "
                         "exports a new inset version and the manifest, uploads inset-<v>/, inset-lo-<v>/, inset-<v>.json "
                         "and the manifest, the manifest last, then deletes the older inset's objects once the live "
                         "manifest names the new list")
    ap.add_argument("--limit-gb", type=float, default=None,
                    help="passed to engine.webupload (its default refuses over 2 GB: the manager's word first)")
    ap.add_argument("--ambient", action="store_true",
                    help="the ambient place labels only (engine/ambientview.py): copies data/ambient/<slug>.json in as "
                         "ambient.json, makes ambient-view.json when stale, uploads both and the manifest, the manifest last")
    ap.add_argument("--terrain", action="store_true",
                    help="the terrain grid only (engine/terraingrid.py): exports terrain and manifest and uploads terrain/ "
                         "and the manifest, the manifest last")
    ap.add_argument("--ground", action="store_true",
                    help="MSFS's ground along the route only (engine/simground.py, from the journey folder's *.probes.csv): "
                         "exports ground-<v>.json and the manifest, uploads both, the manifest last, then deletes older "
                         "ground files once the live manifest names the new one")
    ap.add_argument("--speeds", action="store_true",
                    help="the speed films only (engine/webexport.speed_films): no re-pick, the base film untouched; exports "
                         "speeds and manifest and uploads drone/speed/ and the manifest, the manifest last")
    a = ap.parse_args(argv)
    data = Path(a.data)
    rails = data.parent / "rails" / f"{a.slug}.json"
    if rails.exists() and json.loads(rails.read_text(encoding="utf-8")).get("metricCrs"):
        os.environ.setdefault("JE_METRIC_CRS", json.loads(rails.read_text(encoding="utf-8"))["metricCrs"])
    from .imagery import env
    from .locks import cpu
    from .package import PACKAGES
    from .tourgen import narration_wavs
    name = f"{a.slug}-streetview"
    pkg_dir, web = PACKAGES / name, data / "web" / a.slug
    stamp = time.strftime("%Y%m%dT%H%M%S")
    if a.dry_run:
        for r in repick(pkg_dir, env("GOOGLE_MAPS_SERVER_API_KEY"), stamp, write=False):
            log(json.dumps(r, ensure_ascii=False))
        return 0
    rb = rollback_copy(web, data / "web-rollback", stamp, inset=a.inset)
    if a.ground:
        from . import simground as SG
        if not list((data / "journeys" / a.slug).glob("*.probes.csv")):
            raise SystemExit(f"no probe readings: {data / 'journeys' / a.slug}/*.probes.csv")
        if SG.current(web) is not None:
            shutil.copy2(SG.current(web), rb / SG.current(web).name)
        job = json.loads((data / "tourd" / a.request / "job.json").read_text(encoding="utf-8"))
        from . import webexport as WE
        with cpu("republish", f"webexport ground+manifest {a.slug}"):
            WE.export(name, data, None, {"ground", "manifest"}, drone=True, narration_wavs=narration_wavs(job.get("narration")))
        cur = SG.current(web)
        if cur is None:
            raise SystemExit("no ground file made (no drone track?)")
        log(f"exported {cur.name} and the manifest")
        r = subprocess.run([sys.executable, "-m", "engine.webupload", a.slug, "--data", str(data), "--only",
                            f"{cur.name},manifest.json"], cwd=str(ROOT))
        if r.returncode:
            return r.returncode
        return prune_remote(a.slug, cur.name, [cur.name], kind="ground")
    log(f"rollback set: {rb}")
    if a.speeds or a.terrain or a.ambient:
        part, upload = (("speeds", UPLOAD_SPEEDS) if a.speeds else ("terrain", UPLOAD_TERRAIN) if a.terrain
                        else ("ambient", UPLOAD_AMBIENT))
        if a.ambient and not (data / "ambient" / f"{a.slug}.json").exists():
            raise SystemExit(f"no places: {data / 'ambient' / f'{a.slug}.json'}")
        job = json.loads((data / "tourd" / a.request / "job.json").read_text(encoding="utf-8"))
        from . import webexport as WE
        with cpu("republish", f"webexport {part}+manifest {a.slug}"):
            WE.export(name, data, None, {part, "manifest"}, drone=True, narration_wavs=narration_wavs(job.get("narration")))
        log(f"exported {part} and the manifest")
        r = subprocess.run([sys.executable, "-m", "engine.webupload", a.slug, "--data", str(data), "--only", upload],
                           cwd=str(ROOT))
        return r.returncode
    if a.inset:
        job = json.loads((data / "tourd" / a.request / "job.json").read_text(encoding="utf-8"))
        from . import webexport as WE
        with cpu("republish", f"webexport inset+manifest {a.slug}"):
            WE.export(name, data, None, {"inset", "manifest"}, drone=True, narration_wavs=narration_wavs(job.get("narration")))
        from . import insetfiles as IF
        cur = IF.current(web)
        keep = IF.parts_of(web, cur.name)
        log(f"exported the inset ({cur.name}) and the manifest")
        r = subprocess.run([sys.executable, "-m", "engine.webupload", a.slug, "--data", str(data), "--only",
                            ",".join(keep + ["manifest.json"])]
                           + (["--limit-gb", f"{a.limit_gb:g}"] if a.limit_gb else []), cwd=str(ROOT))
        if r.returncode:
            return r.returncode
        return prune_remote(a.slug, cur.name, keep)
    rows = repick(pkg_dir, env("GOOGLE_MAPS_SERVER_API_KEY"), stamp)
    for r in rows:
        log(json.dumps(r, ensure_ascii=False))
    # webexport keeps a panos/NNN.jpg already there; adding a pano renumbers those after it, so they are cleared
    # (the rollback set holds them).
    for d in ("panos", "panos-lo"):
        if (web / d).is_dir():
            shutil.rmtree(web / d)
    job = json.loads((data / "tourd" / a.request / "job.json").read_text(encoding="utf-8"))
    from . import webexport as WE
    with cpu("republish", f"webexport panos+manifest {a.slug}"):
        WE.export(name, data, None, {"panos", "manifest"}, drone=True, narration_wavs=narration_wavs(job.get("narration")))
    log("exported panos and manifest")
    r = subprocess.run([sys.executable, "-m", "engine.webupload", a.slug, "--data", str(data), "--only", UPLOAD_ONLY],
                       cwd=str(ROOT))
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
