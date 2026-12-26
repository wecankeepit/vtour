"""A drone film's camera track without holding it as Python objects (2026-11-23: the LA ride's 100 min film is 360k
frames; its camera CSV read as a list of dicts was about 0.7 GB, and drone/track.json's rows as lists about 0.2 GB,
on a 16 GB PC with 2-3 GB free while the flight sim's machine was being driven).

camera_columns  the camera CSV (camera-msfs*.csv) as numpy columns, read a row at a time
write_track     drone/track.json written a chunk of rows at a time: byte for byte what json.dumps wrote before
read_track      drone/track.json back: its head and route as JSON, its rows as one float64 array, parsed a few MB
                at a time (rows=False: the head and route only)

Each long loop calls memguard.check (engine/memguard.py), so a PC short of memory stops the stage cleanly instead of
paging until it freezes.
"""
from __future__ import annotations

import csv
import json
from array import array
from pathlib import Path

import numpy as np

TRACK_COLUMNS = ["t", "s", "lat", "lon", "altEll", "heading", "pitch", "roll", "phase", "stop", "sView"]
TRACK_PHASES = {"title": 0, "cruise": 1, "approach": 2, "dwell": 3, "depart": 4, "end": 5, "gap": 6}
# (column, the camera CSV's header) for the float columns
CAMERA_FLOATS = (("t", "t"), ("s", "s"), ("lat", "lat"), ("lon", "lon"), ("altEll", "altEllipsoidM"),
                 ("heading", "headingDeg"), ("pitch", "pitchDeg"), ("roll", "rollDeg"), ("agl", "altAglM"))
GUARD_EVERY = 20000  # rows between memory checks
CHUNK_ROWS = 20000   # rows per write
CHUNK_BYTES = 4 << 20  # bytes of rows per parse


def _guard(stage: str) -> None:
    from . import memguard
    memguard.check(stage)


def camera_columns(rows) -> dict:
    """The camera track as columns: t, s, lat, lon, altEll, heading, pitch, roll, agl (float64, each the CSV's own
    value), phase (int8, TRACK_PHASES; an unknown phase is 1, cruise) and stop (int32, -1 for none). rows: the CSV's
    path, read a row at a time, or an iterable of its rows as dicts (a float column a dict lacks is NaN)."""
    names = [h for _, h in CAMERA_FLOATS]

    def values():
        if isinstance(rows, (str, Path)):
            with open(rows, encoding="utf-8", newline="") as fh:
                rd = csv.reader(fh)
                head = next(rd)
                ix = [head.index(n) for n in names] + [head.index("phase"), head.index("stop")]
                for r in rd:
                    if r:
                        yield [r[i] for i in ix]
        else:
            for r in rows:
                yield [r.get(n, "nan") for n in names] + [r.get("phase"), r.get("stop", "")]

    fl = [array("d") for _ in CAMERA_FLOATS]
    ph, st = array("b"), array("i")
    for n, v in enumerate(values()):
        for a, x in zip(fl, v):
            a.append(float(x))
        ph.append(TRACK_PHASES.get(v[-2], 1))
        st.append(int(v[-1]) if v[-1] not in ("", None) else -1)
        if n % GUARD_EVERY == 0:
            _guard("drone track: reading the camera CSV")
    cols = {k: np.array(a, np.float64) for (k, _), a in zip(CAMERA_FLOATS, fl)}
    cols["phase"] = np.array(ph, np.int8)
    cols["stop"] = np.array(st, np.int32)
    return cols


def write_track(f: Path, head: dict, cols: dict, sview, route: list) -> None:
    """drone/track.json = {**head, "rows": [[t, s, lat, lon, altEll, heading, pitch, roll, phase, stop,
    round(sView, 2)], ...], "route": route}, written CHUNK_ROWS rows at a time (via a .tmp, then replaced), the same
    bytes as json.dumps(track, separators=(",", ":"))."""
    sep = (",", ":")
    names = ("t", "s", "lat", "lon", "altEll", "heading", "pitch", "roll")
    n = min(len(cols["t"]), len(sview))
    tmp = f.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(head, separators=sep)[:-1] + ',"rows":[')
        for a in range(0, n, CHUNK_ROWS):
            b = min(n, a + CHUNK_ROWS)
            part = [cols[k][a:b].tolist() for k in names] + [
                cols["phase"][a:b].tolist(), cols["stop"][a:b].tolist(), [round(float(x), 2) for x in sview[a:b]]]
            fh.write(("," if a else "") + json.dumps([list(r) for r in zip(*part)], separators=sep)[1:-1])
            _guard("drone track: writing track.json")
        fh.write('],"route":' + json.dumps(route, separators=sep) + "}")
    tmp.replace(f)


def read_track(f: Path, rows: bool = True) -> dict:
    """drone/track.json: its head and route as JSON; rows=True: its rows as one (n, columns) float64 array (phase and
    stop whole numbers in it), parsed CHUNK_BYTES at a time; rows=False: no rows. A file not laid out as write_track
    writes it (no "rows":[ ... ],"route": in that order) is read whole."""
    raw = Path(f).read_bytes()
    i, j = raw.find(b'"rows":['), raw.rfind(b'],"route":')
    if i < 0 or j < i:
        doc = json.loads(raw)
        if rows:
            ncol = len(doc.get("columns") or TRACK_COLUMNS)
            doc["rows"] = np.array(doc.get("rows") or [], np.float64).reshape(-1, ncol)
        else:
            doc.pop("rows", None)
        return doc
    doc = json.loads(raw[:i] + b'"rows":[]' + raw[j + 1:])
    if not rows:
        del doc["rows"]
        return doc
    ncol = len(doc.get("columns") or TRACK_COLUMNS)
    parts, a, end = [], i + len(b'"rows":['), j
    while a < end:
        b = raw.find(b"],[", min(end, a + CHUNK_BYTES), end)
        b = end if b < 0 else b + 1
        text = raw[a:b].translate(None, b"[]").decode("ascii")
        if text:
            parts.append(np.array(text.split(","), np.float64))
        a = b + 1
        _guard("drone track: reading track.json")
    doc["rows"] = np.concatenate(parts).reshape(-1, ncol) if parts else np.zeros((0, ncol))
    return doc


def dwell_runs(rows) -> list[tuple[int, int, int]]:
    """[(first frame, end frame (exclusive), stop)]: each stop's dwell in a track's rows (one row a frame, column 8
    the phase, 3 the dwell, column 9 the stop): a read_track array or lists."""
    if isinstance(rows, np.ndarray):
        pairs = zip(rows[:, 8].astype(np.int64).tolist(), rows[:, 9].astype(np.int64).tolist()) if len(rows) else ()
    else:
        pairs = ((int(r[8]), r[9]) for r in rows)
    runs: list[list[int]] = []
    for n, (ph, stop) in enumerate(pairs):
        if ph == 3:
            stop = int(stop)
            if runs and runs[-1][1] == n and runs[-1][2] == stop:
                runs[-1][1] = n + 1
            else:
                runs.append([n, n + 1, stop])
    return [tuple(x) for x in runs]
