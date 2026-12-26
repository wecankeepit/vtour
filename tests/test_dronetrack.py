"""The drone track without Python lists (engine/dronetrack.py, 2026-11-23: the LA ride's 100 min film is 360k frames):
the camera CSV as columns, track.json written and read in pieces with the same bytes and values as before, the view
centres unchanged, and the memory guard stopping a stage short of memory. python -m unittest tests.test_dronetrack"""
import csv
import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from engine import dronetrack as DT
from engine import memguard
from engine import webexport as WE
from tests.test_drone_sview import chase_rows, hairpin_rail, straight_rail

HEADER = ["t", "s", "lat", "lon", "altMslM", "altAglM", "groundMslM", "altEllipsoidM", "headingDeg", "pitchDeg",
          "rollDeg", "speedMps", "phase", "stop"]


def old_view_centre_s(rows, rail, window_m=150.0, tie_m=10.0):
    """webexport.view_centre_s as it was before 2026-11-23 (rows as dicts), the reference."""
    S = rail["samples"]
    ss = np.array([p["s"] for p in S], float)
    k = math.cos(math.radians(S[0]["lat"]))
    xy = np.array([[math.radians(p["lon"]) * 6371008.8 * k, math.radians(p["lat"]) * 6371008.8] for p in S])
    a, ab = xy[:-1], xy[1:] - xy[:-1]
    l2 = np.maximum((ab ** 2).sum(1), 1e-9)
    s0, s1 = ss[:-1], ss[1:]
    raw = []
    for r in rows:
        s_cam = float(r["s"])
        pitch = float(r["pitchDeg"])
        agl = float(r["altAglM"])
        d = agl / math.tan(math.radians(-pitch)) if pitch < -3 else 2000.0
        h = math.radians(float(r["headingDeg"]))
        c = np.array([math.radians(float(r["lon"])) * 6371008.8 * k + d * math.sin(h),
                      math.radians(float(r["lat"])) * 6371008.8 + d * math.cos(h)])
        j = np.nonzero((s1 >= s_cam - window_m) & (s0 <= s_cam + window_m))[0]
        if not len(j):
            raw.append(s_cam)
            continue
        t = np.clip(((c - a[j]) * ab[j]).sum(1) / l2[j], 0.0, 1.0)
        dist = np.hypot(*(c - (a[j] + t[:, None] * ab[j])).T)
        sp = s0[j] + t * (s1[j] - s0[j])
        near = dist <= dist.min() + tie_m
        raw.append(float(sp[near][np.argmin(np.abs(sp[near] - s_cam))]))
    dwell = {}
    for r in rows:
        if r.get("phase") == "dwell" and str(r.get("stop", "")) != "":
            dwell.setdefault(int(r["stop"]), []).append(float(r["s"]))
    stand = {i: float(np.median(v)) for i, v in dwell.items()}
    out, prev, prev_cam = [], None, None
    for r, v in zip(rows, raw):
        s_cam = float(r["s"])
        if prev is not None and s_cam >= prev_cam:
            v = max(v, prev)
        st = int(r["stop"]) if str(r.get("stop", "")) != "" else None
        if st in stand and r.get("phase") in ("approach", "dwell"):
            v = stand[st] if r.get("phase") == "dwell" else min(v, stand[st])
        out.append(v)
        prev, prev_cam = v, s_cam
    return out


def old_track(rows, sview, head, route):
    """The track as export built it before 2026-11-23: every row a list, the whole dumped at once."""
    ph = {"title": 0, "cruise": 1, "approach": 2, "dwell": 3, "depart": 4, "end": 5, "gap": 6}
    return json.dumps({**head, "rows": [[float(r["t"]), float(r["s"]), float(r["lat"]), float(r["lon"]),
                                         float(r["altEllipsoidM"]), float(r["headingDeg"]), float(r["pitchDeg"]),
                                         float(r["rollDeg"]), ph.get(r["phase"], 1),
                                         int(r["stop"]) if r["stop"] != "" else -1, round(sv, 2)]
                                        for r, sv in zip(rows, sview)], "route": route}, separators=(",", ":"))


def ride(rail, n=900):
    """A camera CSV's rows (strings, as csv reads them): cruise, an approach and dwell at stop 0, a phase the track
    does not know, the title and end."""
    s_list = [12.0 + 0.37 * k + 1e-7 * k * k for k in range(n)]
    phases = {k: "approach" for k in range(300, 360)}
    phases.update({k: "dwell" for k in range(360, 420)})
    phases.update({0: "title", 1: "title", n - 1: "end", 500: "hover"})
    stops = {k: 0 for k in range(300, 420)}
    out = []
    for r in chase_rows(rail, s_list, phases, stops):
        out.append({"t": repr(float(r["t"])), "s": repr(float(r["s"])), "lat": repr(float(r["lat"])), "lon": repr(float(r["lon"])),
                    "altMslM": "480.25", "altAglM": repr(float(r["altAglM"])), "groundMslM": "390.25",
                    "altEllipsoidM": repr(float(446.92 + r["s"] / 1000)), "headingDeg": repr(float(r["headingDeg"])),
                    "pitchDeg": repr(float(r["pitchDeg"])), "rollDeg": "0.0", "speedMps": "1.4", "phase": r["phase"],
                    "stop": str(r["stop"])})
    return out


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, HEADER)
        w.writeheader()
        w.writerows(rows)


HEAD = {"format": "vtour-drone-track/1", "fps": 60.0, "frames": 900, "hfovDeg": 72.04, "film": "f.mp4",
        "camera": "c.csv", "columns": list(DT.TRACK_COLUMNS), "phases": list(DT.TRACK_PHASES),
        "about": "route: [s, lat, lon, ground ellipsoid height]; rows", "ground": "Re:Earth"}


class Track(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.rail = straight_rail(length=600.0)
        self.rows = ride(self.rail)
        write_csv(self.d / "c.csv", self.rows)
        self.route = [[round(p["s"], 1), p["lat"], p["lon"], 12.5] for p in self.rail["samples"]]

    def tearDown(self):
        self.tmp.cleanup()

    def test_columns_from_the_file_and_from_dicts(self):
        a = DT.camera_columns(self.d / "c.csv")
        b = DT.camera_columns(self.rows)
        self.assertEqual(sorted(a), sorted(b))
        for k in a:
            np.testing.assert_array_equal(a[k], b[k])
        self.assertEqual(a["phase"][500], 1)                 # an unknown phase is cruise, as before
        self.assertEqual(a["stop"][0], -1)
        self.assertEqual(int(a["stop"][300]), 0)
        self.assertEqual(a["t"].tolist(), [float(r["t"]) for r in self.rows])

    def test_view_centres_are_the_old_ones(self):
        for rail in (self.rail, hairpin_rail()):
            rows = self.rows if rail is self.rail else ride(rail, 600)
            old = old_view_centre_s(rows, rail)
            self.assertEqual(WE.view_centre_s(DT.camera_columns(rows), rail), old)
            self.assertEqual(WE.view_centre_s(rows, rail), old)  # dicts still work

    def test_the_mask_where_s_steps_back(self):
        rail = straight_rail(length=600.0)
        rail["samples"][40]["s"] -= 30.0                      # s not monotone: the mask, as before
        self.assertEqual(WE.view_centre_s(DT.camera_columns(self.rows), rail), old_view_centre_s(self.rows, rail))

    def test_track_bytes_are_the_old_ones_in_any_chunking(self):
        sv = old_view_centre_s(self.rows, self.rail)
        want = old_track(self.rows, sv, HEAD, self.route)
        cols = DT.camera_columns(self.d / "c.csv")
        for chunk in (7, 900, 20000):
            with mock.patch.object(DT, "CHUNK_ROWS", chunk):
                DT.write_track(self.d / "track.json", HEAD, cols, sv, self.route)
            self.assertEqual((self.d / "track.json").read_text(encoding="utf-8"), want)
        self.assertFalse((self.d / "track.tmp").exists())

    def test_read_track_gives_the_values_json_gives(self):
        sv = old_view_centre_s(self.rows, self.rail)
        DT.write_track(self.d / "track.json", HEAD, DT.camera_columns(self.d / "c.csv"), sv, self.route)
        whole = json.loads((self.d / "track.json").read_text(encoding="utf-8"))
        for size in (64, 1000, 4 << 20):
            with mock.patch.object(DT, "CHUNK_BYTES", size):
                tr = DT.read_track(self.d / "track.json")
            self.assertEqual(tr["rows"].shape, (900, 11))
            self.assertEqual(tr["rows"].tolist(), whole["rows"])
            self.assertEqual({k: v for k, v in tr.items() if k != "rows"},
                             {k: v for k, v in whole.items() if k != "rows"})
        head = DT.read_track(self.d / "track.json", rows=False)
        self.assertNotIn("rows", head)
        self.assertEqual(head["frames"], 900)
        self.assertEqual(head["route"], whole["route"])
        # a track laid out otherwise (indented) is read whole, to the same values
        (self.d / "ind.json").write_text(json.dumps(whole, indent=1), encoding="utf-8")
        self.assertEqual(DT.read_track(self.d / "ind.json")["rows"].tolist(), whole["rows"])
        # no rows at all
        DT.write_track(self.d / "empty.json", HEAD, DT.camera_columns([]), [], [])
        self.assertEqual(json.loads((self.d / "empty.json").read_text(encoding="utf-8"))["rows"], [])
        self.assertEqual(DT.read_track(self.d / "empty.json")["rows"].shape, (0, 11))

    def test_dwell_runs_from_the_array(self):
        sv = old_view_centre_s(self.rows, self.rail)
        DT.write_track(self.d / "track.json", HEAD, DT.camera_columns(self.d / "c.csv"), sv, self.route)
        whole = json.loads((self.d / "track.json").read_text(encoding="utf-8"))["rows"]
        self.assertEqual(DT.dwell_runs(DT.read_track(self.d / "track.json")["rows"]), DT.dwell_runs(whole))
        self.assertEqual(DT.dwell_runs(whole), [(360, 420, 0)])
        self.assertEqual(DT.dwell_runs(np.zeros((0, 11))), [])

    def test_refresh_sview_rewrites_only_that_column(self):
        out = self.d / "web"
        (out / "drone").mkdir(parents=True)
        zero = [0.0] * len(self.rows)
        DT.write_track(out / "drone" / "track.json", HEAD, DT.camera_columns(self.d / "c.csv"), zero, self.route)
        _, old, new = WE.refresh_sview(out, self.d, self.rail)
        sv = old_view_centre_s(self.rows, self.rail)
        self.assertEqual(old, zero)
        self.assertEqual(new, [round(v, 2) for v in sv])
        self.assertEqual((out / "drone" / "track.json").read_text(encoding="utf-8"),
                         old_track(self.rows, sv, HEAD, self.route))

    def test_memory_guard_stops_the_csv_read(self):
        with mock.patch.dict(os.environ, {"JE_MEMGUARD": "1"}), \
                mock.patch.object(memguard, "status", return_value=(0.4, 0.8)):
            with self.assertRaises(memguard.MemoryGuard) as cm:
                DT.camera_columns(self.d / "c.csv")
        self.assertIn("reading the camera CSV", str(cm.exception))
        with mock.patch.dict(os.environ, {"JE_MEMGUARD": "1"}), \
                mock.patch.object(memguard, "status", return_value=(3.0, 0.3)):
            self.assertEqual(len(DT.camera_columns(self.d / "c.csv")["t"]), 900)   # enough free: goes on


if __name__ == "__main__":
    unittest.main()
