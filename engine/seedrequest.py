"""tourd's candidates stage in area mode (JE_SEED_MODE=area): the area-first pipeline (engine/seedstage.py), worker2's
route chooser (engine/routechoose.py choose_for_request, in-process) for the alternatives, and the request document's fields as the contract in
docs/VTOUR-GENERATE.md ("Area-first stop candidates in the request") sets them. The corridor path (engine/tourstops.py)
stays the default and the fallback.

A request never hangs here: a lookup that is off, capped, held or fails, grading cut short by a cap, a chooser or an
upload that fails, each is named in seed.warnings and the request still reaches candidates_ready.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

from . import seedstage as SST

SWITCH = "JE_SEED_MODE"
REQUEST_ROWS = 150          # rows in the request: the top by rank, plus every place an alternative uses
DOC_BUDGET_BYTES = 800_000  # the request's encoded size kept under this (Firestore's limit is 1 MiB)
TEXT_MAX = 400              # a row's why and blurb
LINE_MAX = 200              # an alternative's line, thinned
OUTLINE_MAX = 72
BUCKET = "your-project-id.firebasestorage.app"
CHOOSE_LIMIT_S = 120.0      # the chooser's own overall limit (worker2's default)


def seed_mode() -> str:
    """"area" (the default) or "corridor" (explicit fallback via JE_SEED_MODE=corridor)."""
    return "corridor" if (os.environ.get(SWITCH) or "").strip().lower() == "corridor" else "area"


def thin(points: list, n: int) -> list:
    if len(points) <= n:
        return list(points)
    step = (len(points) - 1) / (n - 1)
    return [points[round(i * step)] for i in range(n)]


def latlon(points: list, n: int) -> list[dict]:
    """Points thinned to n, as [{lat, lon}, ...]: a Firestore array cannot hold arrays (route.line has the same
    shape). Takes [lon, lat] pairs (GeoJSON order: the area outline, the chooser's first request block) or
    {lat, lon} maps (lng accepted; the chooser's request block since 54c2704)."""
    def one(p):
        if isinstance(p, dict):
            return {"lat": round(float(p["lat"]), 6), "lon": round(float(p.get("lon", p.get("lng"))), 6)}
        return {"lat": round(float(p[1]), 6), "lon": round(float(p[0]), 6)}
    return [one(p) for p in thin(points or [], n)]


def no_nested_arrays(v):
    """Any array left inside an array (a field from the pipeline or the chooser this module does not shape) becomes
    {"items": [...]}: the request write must never fail on Firestore's rule."""
    if isinstance(v, dict):
        return {k: no_nested_arrays(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [{"items": no_nested_arrays(list(x))} if isinstance(x, (list, tuple)) else no_nested_arrays(x) for x in v]
    return v


def contract_row(r: dict) -> dict:
    """A candidates-file row as the request carries it: the corridor row's fields (title, s, offRouteM, selected,
    ...) and the area-first ones; never another site's text (evidence: links only)."""
    def cut(t):
        t = str(t or "")
        return t if len(t) <= TEXT_MAX else t[:TEXT_MAX - 1].rstrip() + "…"
    row = {"id": r["id"], "title": r["name"], "lat": r["lat"], "lon": r["lon"], "s": r.get("s", 0.0),
           "offRouteM": r.get("offRouteM", 0.0), "kind": r.get("kind") or "place", "source": r.get("source"),
           "sourceUrl": r.get("sourceUrl"), "blurb": cut(r.get("blurb")), "score": r.get("score"), "why": cut(r.get("why")),
           "selected": False, "alsoIn": r.get("alsoIn") or [], "rank": r.get("rank"), "order": r.get("order"),
           "grade": r.get("grade")}
    if r.get("nameOriginal"):
        row["titleOriginal"] = r["nameOriginal"]
    for k in ("judgedOn", "notJudgedOn", "cappedAt", "parts", "citedBy", "webNamed"):
        if r.get(k) is not None:
            row[k] = r[k]
    if r.get("parallel"):
        row["parallel"] = {k: r["parallel"][k] for k in ("priceLevel", "rating") if r["parallel"].get(k) is not None}
    ev = [{"url": e.get("url"), "site": e.get("site"), "title": str(e.get("title") or "")[:200], "kind": e.get("kind")}
          for e in r.get("web") or []]
    if ev:
        row["evidence"] = ev[:12]
    return row


def alternative(alt: dict) -> dict:
    """An alternative as the request carries it: the stops as ids, the line thinned."""
    out = {"key": alt["key"], "label": alt.get("label"), "rule": alt.get("rule"),
           "stops": [s["id"] if isinstance(s, dict) else s for s in alt.get("stops") or []],
           "driveS": alt.get("driveS"), "driveM": alt.get("driveM"), "interest": alt.get("interest"),
           "line": latlon(alt.get("line") or [], LINE_MAX), "estimates": alt.get("estimates") or {},
           "note": alt.get("note") or (f"the same stops as {alt['sameAs']}" if alt.get("sameAs") else None)}
    return out


def default_key(routes: dict) -> str | None:
    """The chooser's own defaultKey when it gives one; else the exactly-N route (the stop count is a target the
    route must hit, the owner 2026-11-25), else the first alternative with stops."""
    alts = routes.get("alternatives") or []
    if routes.get("defaultKey") and any(a["key"] == routes["defaultKey"] for a in alts):
        return routes["defaultKey"]
    for key in ("interestingN", "interesting"):
        if any(a["key"] == key and a.get("stops") for a in alts):
            return key
    return next((a["key"] for a in alts if a.get("stops")), None)


def size_of(fields: dict) -> int:
    return len(json.dumps(fields, ensure_ascii=False, default=str).encode("utf-8"))


def request_fields(out: dict, routes: dict | None, files: dict, spend_usd: float, parallel_usd: float) -> dict:
    """The request's new fields (seed, candidates, alternatives, defaultKey), kept under DOC_BUDGET_BYTES: rows'
    texts capped, lines thinned, then fewer rows (never a row an alternative uses)."""
    plan = dict(out.get("plan") or {})
    plan.pop("weights", None)
    area = dict(out.get("area") or {})
    area["outline"] = latlon(area.get("outline") or [], OUTLINE_MAX)
    lk = out.get("lookups") or {}
    seed = {"mode": "area", "plan": plan, "area": area,
            "sources": {k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items()
                                                               if isinstance(vv, (int, float, str, bool)) or vv is None})
                        for k, v in (out.get("sources") or {}).items() if k != "web"},
            "lookups": {k: lk.get(k) for k in ("provider", "searches", "fetches", "sent", "cached", "capped", "held",
                                               "usd", "stoppedBy") if not isinstance(lk.get(k), list)},
            "spend": {"geminiUsd": round(spend_usd, 6), "parallelUsd": round(parallel_usd, 6)},
            "noGradeValue": out.get("noGradeValue"), "warnings": list(out.get("warnings") or []), "files": files}
    part = (routes or {}).get("request") or routes or {}   # choose_for_request's part for the document
    alts = [alternative(a) for a in part.get("alternatives") or []]
    dk = default_key(part) if part else None
    used = {i for a in alts for i in a["stops"]}
    rows_all = out.get("candidates") or []
    chosen = set(next((a["stops"] for a in alts if a["key"] == dk), []))

    def build(n_rows: int) -> dict:
        top = rows_all[:n_rows]
        ids = {r["id"] for r in top}
        rows = top + [r for r in rows_all[n_rows:] if r["id"] in used and r["id"] not in ids]
        crow = [contract_row(r) for r in rows]
        for r in crow:
            r["selected"] = r["id"] in chosen
        return no_nested_arrays({"seed": seed, "candidates": crow, "alternatives": alts, "defaultKey": dk})
    n = REQUEST_ROWS
    fields = build(n)
    while size_of(fields) > DOC_BUDGET_BYTES and n > 20:
        n = int(n * 0.8)
        fields = build(n)
        if f"the request carries the top {n} candidates (size)" not in seed["warnings"]:
            seed["warnings"].append(f"the request carries the top {n} candidates (size)")
    return fields


def choose(out: dict, req: dict, a: dict, b: dict, full: list, log=None) -> dict:
    """worker2's live chooser (engine/routechoose.py choose_for_request) on every row of this request, in-process
    (no file): the whole output (routes.json), its "request" part ({alternatives, defaultKey}) for the document."""
    from . import routechoose as RC
    doc = {"fromResolved": {"lat": a["lat"], "lon": a["lon"]}, "toResolved": {"lat": b["lat"], "lon": b["lon"]},
           "mode": req["mode"], "stopCount": req.get("stopCount"),
           "seed": {"plan": out.get("plan") or {}, "noGradeValue": out.get("noGradeValue")},
           "candidates": out.get("candidates") or [],
           "route": {"line": [{"lat": la, "lon": lo} for la, lo in thin(list(full), 2000)]}}
    return RC.choose_for_request(doc, line=True, time_limit_s=CHOOSE_LIMIT_S, log=log or (lambda *x, **k: None))


def upload(rid: str, paths: dict[str, Path], gcs=None) -> dict:
    """The full files into the private bucket under the request's own prefix; {name: object path}."""
    from . import webupload as WU
    g = gcs or WU.Gcs(BUCKET)
    out = {}
    for key, p in paths.items():
        name = f"requests/{rid}/seed/{key}.json"
        g.upload(Path(p), name, "application/json")
        out[key] = name
    return out


@contextlib.contextmanager
def request_cpu(owner: str, purpose: str):
    """cpu.lock for a request's MiniLM step when it is free; when a live job holds it the step runs anyway, as the
    corridor ranker always has: a requester is never left waiting on a render."""
    from .locks import CpuBusy, cpu
    cm = cpu(owner, purpose, wait=False)
    try:
        cm.__enter__()
    except CpuBusy:
        cm = None
    try:
        yield
    finally:
        if cm is not None:
            cm.__exit__(None, None, None)


def run_area(*, rid: str, req: dict, a: dict, b: dict, path: dict, full: list, data: Path, workdir: Path, spend,
             progress=None, chooser=None, uploader=None, seeder=None, parallel_spent=None, grade: bool = True) -> dict:
    """The area-first candidates for one request: the fields to write (with status candidates_ready) and what the
    log says. Every outside call can be handed in (tests)."""
    t0 = time.time()
    start = float(getattr(spend, "usd", 0.0) or 0.0)

    def say(key: str, detail: str = "") -> None:
        if progress:
            progress(key, 0, 0, SST.STAGE_NAMES[key].format(n=detail, provider=detail))
    label = lambda end, j: (str((j or {}).get("text") or end.get("displayName") or "")).split(",")[0]  # noqa: E731
    frm = {"lat": a["lat"], "lon": a["lon"], "label": label(a, req.get("from"))}
    to = {"lat": b["lat"], "lon": b["lon"], "label": label(b, req.get("to"))}
    forbid = [str((req.get(k) or {}).get("text") or "").split(",")[0] for k in ("from", "to")]
    out = (seeder or SST.seed)(frm=frm, to=to, full_latlon=full, direct_m=float(path["distance"]),
                               direct_s=float(path.get("time") or 0) / 1000, mode=req["mode"], prompt=req.get("prompt") or "",
                               data=data, run_key=rid, web="auto", forbid=forbid, spend=spend, progress=say, grade=grade, cpu=request_cpu,
                               on_held="warn")
    warnings = out.setdefault("warnings", [])
    say("choose")
    routes = None
    try:
        routes = (chooser or (lambda o: choose(o, req, a, b, full)))(out)
        warnings.extend(f"route chooser: {n}" for n in routes.get("notes") or [])
    except Exception as ex:
        warnings.append(f"the route chooser failed ({type(ex).__name__}: {str(ex)[:160]}); no alternatives, the "
                        "candidates stand")
    workdir = Path(workdir)
    (workdir / "seed").mkdir(parents=True, exist_ok=True)
    pc = workdir / "seed" / "candidates.json"
    pc.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    paths = {"candidates": pc}
    if routes is not None:
        pr = workdir / "seed" / "routes.json"
        pr.write_text(json.dumps(routes, ensure_ascii=False, default=str), encoding="utf-8")
        paths["routes"] = pr
    files = {}
    try:
        files = (uploader or (lambda ps: upload(rid, ps)))(paths)
    except Exception as ex:
        warnings.append(f"the full files could not be uploaded ({type(ex).__name__}); they are on the PC only")
    par = float(((out.get("lookups") or {}).get("usd") if (out.get("lookups") or {}).get("provider") == "parallel"
                 else 0.0) or 0.0)
    fields = request_fields(out, routes, files, float(getattr(spend, "usd", 0.0) or 0.0) - start,
                            par if parallel_spent is None else parallel_spent)
    n = len(fields["candidates"])
    note = (f"{len(out.get('candidates') or [])} places in the area ({n} in the request), "
            f"{sum(1 for r in out.get('candidates') or [] if r.get('grade'))} graded, "
            f"{len(fields['alternatives'])} routes to choose from"
            + (f"; {len(warnings)} warning{'s' if len(warnings) != 1 else ''}: " + "; ".join(warnings) if warnings else "")
            + f" (took {time.time() - t0:.0f} s)")
    return {**fields, "candidatesNote": note[:1500], "status": "candidates_ready", "error": None, "progress": None}
