"""Pass-consistent Street View selection.

A Rail's nearest-pano selection mixes capture passes: two drives of the same
month (fog and clear sky, different lanes) alternate pano by pano, and a
hyperlapse of them flickers (gate 13b, Golden Gate). This groups the official
panos along the Rail into passes and lets each stretch between stops follow
one pass.

1. Walk: from the selection's panos, follow each pano's links and its other
   dates at the same spot (data.time) through the Maps JavaScript
   StreetViewService, keeping the walk within WALK_M of the Rail. It is
   metadata only: no StreetViewPanorama is created, and Dynamic Street View
   bills only panorama objects (sv_capture.mjs graph mode; results kept in
   data/passes/<slug>/graph-log.json and reused; kept for the billing audit).
2. Group: official (Google) panos within NEAR_M of the Rail; a pass is a
   connected chain of linked panos with the same capture month.
   JE_PASS_MERGE=1 (scored Nov 4, 2026; not yet the default) also joins
   same-month chains that meet end to end along the Rail within GAP_M
   (overlapping by at most MERGE_OVERLAP_M): one drive whose links break,
   as two Key Highway 2026-09 chains 10 m apart.
3. Select, per stretch between stops: the pass with the longest continuous
   run (gaps up to GAP_M; runs within TIE_M are a tie), ties to the newer
   month, then more panos; other
   passes only fill gaps over GAP_M, each gap from the pass with the longest
   run inside it. Passes from OLD_BEFORE on are preferred, as the package's
   date rule prefers them: an older pass is chosen only where no newer one
   has a pano in the stretch or gap.
   JE_PASS_RULE=v4 (scored Nov 4, 2026; not yet the default): the newest
   pass whose runs cover at least COVER of the stretch (or gap) wins, even
   where an older pass has the longer run; below that, the rule above.
4. Date rule, as in the package: a pre-OLD_BEFORE pick (a gap fill) is
   swapped for the newest pano from OLD_BEFORE on within NEWER_NEAR_M, or
   dropped when that pano is already picked. Gap fills need this: a fill
   takes the old drive where no newer pano lies strictly inside the gap,
   while newer ones sit 2 to 9 m past its ends (Fell's Point, Penn).
5. Thin: a pano not yet captured is dropped where its neighbours stay
   within THIN_M of each other, so a dense pass (some 2026 drives are 5 m
   apart) costs no more loads than the package's usual 10 m spacing; a
   captured pano costs nothing and is kept. JE_PASS_THIN_M=0 keeps all.

Flicker risk is counted as month changes between consecutive panos along the
Rail (and pass changes, which also catch same-month passes).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from shapely.geometry import Point

from .geo import haversine_m, to_metric

WALK_M = 20.0
NEAR_M = 15.0
GAP_M = 20.0
TIE_M = 10.0  # runs this close in length are a tie (one pano spacing); the newer month wins
OLD_BEFORE = "2015"  # as engine/package.py: passes before this are used only where no newer pass reaches
NEWER_NEAR_M = 10.0  # as engine/package.py's date rule
RULE = os.environ.get("JE_PASS_RULE", "v3")
MERGE = os.environ.get("JE_PASS_MERGE", "") == "1"
MERGE_OVERLAP_M = 5.0  # chains overlapping more than this run side by side (two lanes or directions): not merged
COVER = float(os.environ.get("JE_PASS_COVER", "0.8"))  # v4: share of a stretch the newest pass must cover
SPACING_M = 10.0  # one pano spacing: a run of n panos covers its span plus this
THIN_M = float(os.environ.get("JE_PASS_THIN_M", "12.5"))  # largest gap thinning may leave


def walk(slug: str, seeds: list[str], rail: dict, cap_dir: Path, root: Path) -> dict:
    """Metadata records {panoId: {...}} for every pano reachable from seeds."""
    log_path = cap_dir / "graph-log.json"
    known = json.loads(log_path.read_text(encoding="utf-8")).get("graph", {}) if log_path.exists() else {}
    # Keep only good answers: failed calls are asked again.
    known = {k: v for k, v in known.items() if v.get("status") == "OK"}
    job = {"seeds": seeds, "rail": [[p["lat"], p["lon"]] for p in rail["samples"]], "maxDistM": WALK_M,
           "known": known, "maxPanos": 20000}
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "graph-job.json").write_text(json.dumps(job), encoding="utf-8")
    env = {**os.environ}
    subprocess.run(["node", str(root / "player" / "scripts" / "sv_capture.mjs"), "graph", str(cap_dir / "graph-job.json"),
                    str(cap_dir)], check=True, env=env, stdout=sys.stderr)
    out = json.loads(log_path.read_text(encoding="utf-8"))
    merged = {**known, **out.get("graph", {})}
    out["graph"] = merged
    log_path.write_text(json.dumps(out), encoding="utf-8")
    return {"records": merged, "metadataCalls": out.get("metadataCalls", 0), "requests": out.get("requests", {})}


def group(records: dict, line, to_s) -> tuple[dict, dict]:
    """Nodes {panoId: {s, lat, lon, month, copyright, offsetM}} and passes {passId: {...}}."""
    nodes = {}
    for pid, r in records.items():
        if r.get("status") != "OK" or r.get("lat") is None or "Google" not in (r.get("copyright") or ""):
            continue
        pt = Point(*to_metric(r["lon"], r["lat"]))
        off = line.distance(pt)
        if off > NEAR_M:
            continue
        nodes[pid] = {"panoId": pid, "lat": r["lat"], "lon": r["lon"], "offsetM": round(off, 1),
                      "s": round(to_s(line.project(pt)), 1), "month": (r.get("date") or "")[:7] or None,
                      "copyright": r.get("copyright"), "description": r.get("description")}
    parent = {k: k for k in nodes}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for pid, r in records.items():
        if pid not in nodes:
            continue
        for ln in r.get("links") or []:
            q = ln.get("pano")
            if q in nodes and nodes[q]["month"] == nodes[pid]["month"]:
                a, b = find(pid), find(q)
                if a != b:
                    parent[a] = b
    comps: dict = {}
    for pid in nodes:
        comps.setdefault(find(pid), []).append(pid)
    if MERGE:
        comps = _merge_end_to_end(comps, nodes)
    ordered = sorted(comps.values(), key=lambda m: min(nodes[p]["s"] for p in m))
    passes = {}
    for k, members in enumerate(ordered, 1):
        pid = f"P{k:03d}"
        ss = sorted(nodes[p]["s"] for p in members)
        for p in members:
            nodes[p]["passId"] = pid
        passes[pid] = {"passId": pid, "month": nodes[members[0]]["month"], "panos": len(members),
                       "s0": ss[0], "s1": ss[-1]}
    return nodes, passes


def _merge_end_to_end(comps: dict, nodes: dict) -> dict:
    """Join same-month chains where one ends and the next starts within GAP_M along the Rail and on the ground."""
    by_month: dict = {}
    for members in comps.values():
        by_month.setdefault(nodes[members[0]]["month"], []).append(sorted(members, key=lambda p: nodes[p]["s"]))
    out = {}
    for chains in by_month.values():
        chains.sort(key=lambda m: nodes[m[0]]["s"])
        merged: list = []
        for m in chains:
            joined = False
            for g in merged:
                a, b = nodes[g[-1]], nodes[m[0]]
                if (-MERGE_OVERLAP_M <= b["s"] - a["s"] <= GAP_M
                        and haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) <= GAP_M + MERGE_OVERLAP_M):
                    g.extend(m)
                    g.sort(key=lambda p: nodes[p]["s"])
                    joined = True
                    break
            if not joined:
                merged.append(list(m))
        for g in merged:
            out[g[0]] = g
    return out


def _runs(ss):
    """Continuous runs (gaps up to GAP_M) of sorted s values: [(s0, s1, n)]."""
    runs, start, prev, n = [], None, None, 0
    for s in ss:
        if start is None:
            start, prev, n = s, s, 1
        elif s - prev <= GAP_M:
            prev, n = s, n + 1
        else:
            runs.append((start, prev, n))
            start, prev, n = s, s, 1
    if start is not None:
        runs.append((start, prev, n))
    return runs


def _best_pass(by_pass, months, lo, hi, exclude=()):
    """The pass with the longest continuous run strictly inside (lo, hi); ties to the newer month, then more panos."""
    scored = []
    for pid, ss in by_pass.items():
        if pid in exclude:
            continue
        inside = [s for s in ss if lo < s < hi]
        if not inside:
            continue
        runs = _runs(inside)
        run = max(runs, key=lambda r: (r[1] - r[0], r[2]))
        cover = min(1.0, sum(r[1] - r[0] + SPACING_M for r in runs) / max(hi - lo, SPACING_M))
        scored.append((run[1] - run[0], months[pid] or "", len(inside), pid, cover))
    if not scored:
        return None
    if OLD_BEFORE:
        scored = [x for x in scored if x[1] >= OLD_BEFORE] or scored
    if RULE == "v4":
        covering = [x for x in scored if x[4] >= COVER]
        if covering:
            return max(covering, key=lambda x: (x[1], x[4], x[2]))[3]
    longest = max(x[0] for x in scored)
    return max((x for x in scored if x[0] >= longest - TIE_M), key=lambda x: (x[1], x[0], x[2]))[3]


def select(nodes: dict, passes: dict, rail: dict, captured=frozenset()) -> tuple[list[dict], list[dict]]:
    """Selected nodes in Rail order and the per-stretch summary. Captured pano ids are never thinned out."""
    months = {k: v["month"] for k, v in passes.items()}
    length = rail["samples"][-1]["s"]
    bounds = sorted({0.0, length, *[st["s"] for st in rail.get("stops", []) if 0 < st["s"] < length]})
    chosen, summary = {}, []
    for lo, hi in zip(bounds, bounds[1:]):
        by_pass: dict = {}
        for n in nodes.values():
            if lo <= n["s"] <= hi:
                by_pass.setdefault(n["passId"], []).append(n["s"])
        for v in by_pass.values():
            v.sort()
        primary = _best_pass(by_pass, months, lo - 0.01, hi + 0.01)
        if primary is None:
            summary.append({"s0": lo, "s1": hi, "primary": None, "panos": 0, "fills": []})
            continue
        sel = {p for p, n in nodes.items() if n["passId"] == primary and lo <= n["s"] <= hi}
        fills = []
        for _ in range(50):
            ss = sorted([lo] + [nodes[p]["s"] for p in sel] + [hi])
            gaps = [(a, b) for a, b in zip(ss, ss[1:]) if b - a > GAP_M]
            added = False
            for a, b in gaps:
                used = {nodes[p]["passId"] for p in sel}
                pid = _best_pass(by_pass, months, a, b, exclude={primary}) or _best_pass(by_pass, months, a, b)
                if pid is None:
                    continue
                new = {p for p, n in nodes.items() if n["passId"] == pid and a < n["s"] < b} - sel
                if new:
                    sel |= new
                    added = True
                    fills.append({"passId": pid, "month": passes[pid]["month"], "s0": round(a, 1), "s1": round(b, 1),
                                  "panos": len(new), "alreadyUsed": pid in used})
            if not added:
                break
        sel, swaps = _date_rule(sel, nodes)
        kept = _thin(sorted(sel, key=lambda p: nodes[p]["s"]), nodes, captured)
        for p in kept:
            chosen[p] = nodes[p]
        summary.append({"s0": lo, "s1": hi, "primary": primary, "month": passes[primary]["month"],
                        "panos": len(kept), "thinned": len(sel) - len(kept), "dateSwaps": swaps, "fills": fills})
    return sorted(chosen.values(), key=lambda n: n["s"]), summary


def _date_rule(sel: set, nodes: dict) -> tuple[set, int]:
    """Swap each pre-OLD_BEFORE pick for the newest newer node within NEWER_NEAR_M (closest on a tie); drop it when
    that node is already picked. Returns (sel, swaps)."""
    if not OLD_BEFORE:
        return sel, 0
    newer = [n for n in nodes.values() if (n["month"] or "") >= OLD_BEFORE]
    out, swaps = set(sel), 0
    for p in sorted(sel):
        n = nodes[p]
        if (n["month"] or "9") >= OLD_BEFORE:
            continue
        near = [(m["month"], -haversine_m(n["lat"], n["lon"], m["lat"], m["lon"]), m["panoId"]) for m in newer
                if abs(m["s"] - n["s"]) <= NEWER_NEAR_M and haversine_m(n["lat"], n["lon"], m["lat"], m["lon"]) <= NEWER_NEAR_M]
        if near:
            out.discard(p)
            out.add(max(near)[2])
            swaps += 1
    return out, swaps


def _thin(ids: list[str], nodes: dict, captured=frozenset()) -> list[str]:
    """Drop an uncaptured pano when the last kept one and the next are within THIN_M of each other (Rail order).
    Every gap left is an original gap or at most THIN_M."""
    if THIN_M <= 0 or len(ids) < 3:
        return ids
    kept = [ids[0]]
    for k in range(1, len(ids) - 1):
        if ids[k] in captured or nodes[ids[k + 1]]["s"] - nodes[kept[-1]]["s"] > THIN_M:
            kept.append(ids[k])
    kept.append(ids[-1])
    return kept


def flicker(panos: list[dict], month_key: str = "month", pass_key: str = "passId") -> dict:
    """Month changes (and pass changes) between consecutive panos along the Rail."""
    ps = sorted(panos, key=lambda p: p["s"])
    months = [(p.get(month_key) or "")[:7] for p in ps]
    out = {"panos": len(ps), "monthChanges": sum(1 for a, b in zip(months, months[1:]) if a != b)}
    if all(p.get(pass_key) for p in ps):
        passes_ = [p[pass_key] for p in ps]
        out["passChanges"] = sum(1 for a, b in zip(passes_, passes_[1:]) if a != b)
    return out
