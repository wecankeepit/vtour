"""The drone's excursion to a site off the road (the owner, 2026-11-30: no foot spurs; the tourer stands at the road point and
the drone visits the site): engine/timeline.py's clock, engine/chase_v2.py's rows, engine/webexport.py's padded narration,
engine/tourreview.py's film seconds. No network, no browser, no renderer: fakes for the scene and the ground.

    .venv\\Scripts\\python -m unittest tests.test_excursion
"""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import chase_v2 as CV  # noqa: E402
from engine import timeline as TL  # noqa: E402
from engine import tourreview as TR  # noqa: E402
from engine import webexport as WE  # noqa: E402
from engine.chase_los import Frame  # noqa: E402
from engine.geo import haversine_m, to_lonlat, to_metric  # noqa: E402

FPS = 10
X0, Y0 = to_metric(-76.6155, 39.2976)


def rail(length=3000.0, places=((500.0, 300.0), (1500.0, 100.0), (2500.0, 1300.0))):
    """An east-going road and a stop at each (s, metres north of the road)."""
    S = []
    for k in range(0, int(length) + 1, 5):
        lon, lat = to_lonlat(X0 + k, Y0)
        S.append({"s": float(k), "lat": lat, "lon": lon, "heading": 90.0})
    stops = []
    for i, (s, north) in enumerate(places):
        lon, lat = to_lonlat(X0 + s, Y0 + north)
        stops.append({"id": f"s{i}", "title": f"Stop {i}", "s": s, "lat": lat, "lon": lon})
    return {"slug": "t", "title": "T", "samples": S, "stops": stops}


def build(rl=None, route_clock=True, narr=6.0):
    rl = rl or rail()
    return TL.build(rl, [], fps=FPS, cruise=10.0, accel=1.0, route_clock=route_clock,
                    narration_s={i: narr for i in range(len(rl["stops"]))})


class Clock(unittest.TestCase):
    def test_an_excursion_only_where_the_site_is_over_150_m_from_the_road_point(self):
        tl = build()
        self.assertEqual([bool(s.excursion) for s in tl.stops], [True, False, True])
        e = tl.stops[0].excursion
        self.assertAlmostEqual(e["distM"], 300.0, delta=1.0)
        self.assertLess(min(e["bearing"], 360.0 - e["bearing"]), 1.5)            # due north of the road
        self.assertAlmostEqual(e["outS"], TL.excursion_leg_s(e["distM"]), places=6)
        self.assertEqual(e["backS"], e["outS"])
        self.assertEqual(e["holdS"], tl.stops[0].dwell_s)

    def test_without_a_route_clock_nothing_changes(self):
        tl = build(route_clock=False)
        self.assertTrue(all(s.excursion is None for s in tl.stops))
        self.assertTrue(all(f.exc is None and f.aim_lat is None for f in tl.frames))

    def test_the_dwell_holds_out_hold_back_with_s_fixed_and_the_phase_dwell(self):
        tl = build()
        ev = next(e for e in tl.events if e["type"] == "stop" and e["stop"] == 0)
        ex = tl.stops[0].excursion
        total = ex["outS"] + ex["holdS"] + ex["backS"]
        self.assertAlmostEqual(ev["t1"] - ev["t0"], total, places=3)
        fr = [f for f in tl.frames if f.stop == 0 and f.phase == "dwell"]
        self.assertAlmostEqual(len(fr), int(total * FPS), delta=1)
        self.assertEqual({round(f.s, 3) for f in fr}, {500.0})                 # the tourer stands
        seq = [f.exc for f in fr]
        self.assertEqual(seq[0], "out")
        self.assertEqual(seq[-1], "back")
        self.assertEqual([k for k, _ in __import__("itertools").groupby(seq)], ["out", "hold", "back"])
        self.assertAlmostEqual(sum(1 for x in seq if x == "hold") / FPS, ex["holdS"], delta=0.2)

    def test_the_narration_starts_as_the_drone_arrives_at_the_site(self):
        tl = build()
        ev = next(e for e in tl.events if e["type"] == "stop" and e["stop"] == 0)
        self.assertAlmostEqual(ev["narrationT0"], ev["t0"] + tl.stops[0].excursion["outS"] + 0.5, places=6)
        ev1 = next(e for e in tl.events if e["type"] == "stop" and e["stop"] == 1)
        self.assertAlmostEqual(ev1["narrationT0"], ev1["t0"] + 0.5, places=6)   # a stop at the road: as before

    def test_the_aim_goes_straight_to_the_site_at_10_m_per_s_and_back(self):
        tl = build()
        rl = rail()
        site = (rl["stops"][0]["lat"], rl["stops"][0]["lon"])
        fr = [f for f in tl.frames if f.stop == 0 and f.phase == "dwell"]
        road = TL._RailIndex(rl["samples"]).at(500.0)
        self.assertLess(haversine_m(fr[0].aim_lat, fr[0].aim_lon, road["lat"], road["lon"]), 1.0)
        hold = [f for f in fr if f.exc == "hold"]
        self.assertLess(haversine_m(hold[0].aim_lat, hold[0].aim_lon, *site), 1.0)
        self.assertLess(haversine_m(fr[-1].aim_lat, fr[-1].aim_lon, road["lat"], road["lon"]), 1.0)
        steps = [haversine_m(a.aim_lat, a.aim_lon, b.aim_lat, b.aim_lon) * FPS for a, b in zip(fr, fr[1:])]
        self.assertLessEqual(max(steps), TL.EXCURSION_MPS * 1.02)
        self.assertGreater(max(steps), TL.EXCURSION_MPS * 0.9)
        # straight: every aim point lies on the line from the road point to the site
        for f in fr[::7]:
            d_line = haversine_m(f.aim_lat, f.aim_lon, road["lat"], road["lon"]) + haversine_m(f.aim_lat, f.aim_lon, *site)
            self.assertAlmostEqual(d_line, 300.0, delta=1.0)

    def test_the_film_is_longer_by_the_excursions_seconds(self):
        with_x, without = build(), build(rail(places=((500.0, 10.0), (1500.0, 10.0), (2500.0, 10.0))))
        added = TL.excursion_added_s(300.0) + TL.excursion_added_s(1300.0)
        self.assertAlmostEqual(with_x.duration_s - without.duration_s, added, delta=0.5)

    def test_the_arithmetic(self):
        self.assertEqual(TL.excursion_added_s(150.0), 0.0)                      # at the limit: the dwell shot's job
        self.assertAlmostEqual(TL.excursion_added_s(300.0), 2 * (30.0 + 4.0))
        self.assertAlmostEqual(TL.excursion_dist_at(1000.0, TL.excursion_leg_s(1000.0)), 1000.0)
        self.assertAlmostEqual(TL.excursion_dist_at(1000.0, 0.0), 0.0)
        half = TL.excursion_dist_at(1000.0, TL.excursion_leg_s(1000.0) / 2)
        self.assertAlmostEqual(half, 500.0, delta=0.01)
        self.assertEqual(TL.film_time(163), "2 min 43 s")
        self.assertEqual(TL.film_time(40), "40 s")

    def test_one_pace_without_spurs(self):
        tl = build()
        moving = [f.v for f in tl.frames if f.phase == "cruise"]
        self.assertAlmostEqual(max(moving), 10.0, delta=0.01)
        between = [f.v for f in tl.frames if f.phase == "cruise" and 600.0 <= f.s <= 1400.0]   # clear of every stop's ramps
        self.assertGreater(min(between), 9.9)                                  # no walking-pace stretches


class FakeScene:
    """No buildings, flat ground: what lay_excursions asks of a Scene."""

    def __init__(self, lat0, lon0):
        self.frame = Frame(lat0, lon0)
        self.prisms = []

    def inside(self, cam):
        return False

    def inside_many(self, cams, margin=0.0):
        return np.zeros(len(cams), bool)

    def blocked(self, cam, tgt, exclude=None):
        return []


def flat_ground(points):
    return [{"ellipsoid": 50.0, "elevation": 20.0} for _ in points]


class Rows(unittest.TestCase):
    """chase_v2.lay_excursions over the rows of a standing tourer."""

    def setUp(self):
        self.rl = rail(places=((500.0, 300.0),))
        self.tl = build(self.rl)
        idx = TL._RailIndex(self.rl["samples"])
        self.track = []
        for f in self.tl.frames:
            here = idx.at(f.s)
            self.track.append({"t": f.t, "s": f.s, "lat": f.aim_lat if f.aim_lat is not None else here["lat"],
                               "lon": f.aim_lon if f.aim_lon is not None else here["lon"], "heading": f.gaze_yaw,
                               "phase": f.phase, "stop": f.stop, "exc": f.exc or "", "v": f.v})
        n = len(self.track)
        lat0, lon0 = self.track[0]["lat"], self.track[0]["lon"]
        self.scene = FakeScene(lat0, lon0)
        fr = self.scene.frame
        tx = np.array([[math.radians(r["lon"] - fr.lon0) * 6371008.8 * fr.k, math.radians(r["lat"] - fr.lat0) * 6371008.8]
                       for r in self.track])
        poser = type("P", (), {"g": np.tile([0.0, 0.0, 50.0, 20.0], (n, 1)), "tx": tx})()
        self.pl = {"pitch": np.full(n, -30.0), "height": np.full(n, 90.0), "poser": poser, "heads": np.full(n, 90.0),
                   "az": np.zeros(n)}
        self.rows = [{"t": r["t"], "s": r["s"], "lat": r["lat"], "lon": r["lon"], "altMslM": 110.0, "altAglM": 90.0,
                      "groundMslM": 20.0, "altEllipsoidM": 140.0, "headingDeg": 90.0, "pitchDeg": -30.0, "rollDeg": 0.0,
                      "speedMps": 0.0, "phase": r["phase"], "stop": r["stop"], "targetLat": r["lat"], "targetLon": r["lon"],
                      "trailM": 156.0, "azOffsetDeg": 0.0} for r in self.track]

    def test_the_rows_outside_the_excursion_and_the_columns_are_untouched(self):
        out = CV.lay_excursions(self.rows, self.track, self.pl, self.scene, ground_fn=flat_ground)
        win = CV.excursion_windows(self.track)
        self.assertEqual(len(win), 1)
        i, j = win[0]
        self.assertTrue(all(out[k] is self.rows[k] for k in range(len(out)) if not i <= k <= j))
        self.assertTrue(all(set(out[k]) == set(self.rows[k]) for k in range(i, j + 1)))   # the CSV's columns, no extras

    def test_the_camera_aims_at_the_aim_point_and_ends_the_hold_on_the_site(self):
        out = CV.lay_excursions(self.rows, self.track, self.pl, self.scene, ground_fn=flat_ground)
        i, j = CV.excursion_windows(self.track)[0]
        site = self.rl["stops"][0]
        hold = [k for k in range(i, j + 1) if self.track[k]["exc"] == "hold"]
        mid = out[hold[len(hold) // 2]]
        self.assertAlmostEqual(mid["targetLat"], site["lat"], places=5)
        self.assertAlmostEqual(mid["targetLon"], site["lon"], places=5)
        # the camera looks at the aim point: its heading is the bearing to it, its pitch down
        self.assertLess(abs(CV._ang_diff(mid["headingDeg"], CV.bearing_deg(mid["lat"], mid["lon"], site["lat"], site["lon"]))), 0.5)
        self.assertLess(mid["pitchDeg"], -20.0)
        # off the road point: at the hold the camera is about a trail from the site, not at the stop
        self.assertGreater(haversine_m(mid["lat"], mid["lon"], site["lat"], site["lon"]), 60.0)
        self.assertLess(haversine_m(mid["lat"], mid["lon"], site["lat"], site["lon"]), 400.0)
        # and it left the road point: the first row aims at the road point, the middle of the way out is on the line
        self.assertAlmostEqual(out[i]["targetLat"], self.track[i]["lat"], places=6)
        k = i + (hold[0] - i) // 2
        self.assertAlmostEqual(out[k]["targetLat"], self.track[k]["lat"], places=6)

    def test_the_excursion_joins_the_planned_rows_at_both_ends(self):
        out = CV.lay_excursions(self.rows, self.track, self.pl, self.scene, ground_fn=flat_ground)
        i, j = CV.excursion_windows(self.track)[0]
        for k in (i, j):
            self.assertLess(abs(CV._ang_diff(out[k]["headingDeg"], 90.0)), 2.0)   # the plan's view heading (east) as it starts and ends
            self.assertAlmostEqual(out[k]["altAglM"], 90.0, delta=1.0)
            self.assertAlmostEqual(out[k]["pitchDeg"], -30.0, delta=0.5)
        self.assertLess(haversine_m(out[i]["targetLat"], out[i]["targetLon"], self.track[i]["lat"], self.track[i]["lon"]), 0.5)
        self.assertLess(haversine_m(out[j]["targetLat"], out[j]["targetLon"], self.track[i]["lat"], self.track[i]["lon"]), 3.0)

    def test_the_camera_climbs_for_context_mid_flight_and_never_below_the_base(self):
        out = CV.lay_excursions(self.rows, self.track, self.pl, self.scene, ground_fn=flat_ground)
        i, j = CV.excursion_windows(self.track)[0]
        out_rows = [k for k in range(i, j + 1) if self.track[k]["exc"] == "out"]
        mid = out_rows[len(out_rows) // 2]
        self.assertGreater(out[mid]["altAglM"], 90.0 + 0.5 * TL.EXCURSION_RISE_M)
        self.assertGreaterEqual(min(out[k]["altAglM"] for k in range(i, j + 1)) + 1e-6, 60.0)

    def test_the_cameras_speed_stays_in_the_planners_limits(self):
        out = CV.lay_excursions(self.rows, self.track, self.pl, self.scene, ground_fn=flat_ground)
        i, j = CV.excursion_windows(self.track)[0]
        fr = self.scene.frame
        xy = [(math.radians(out[k]["lon"] - fr.lon0) * 6371008.8 * fr.k, math.radians(out[k]["lat"] - fr.lat0) * 6371008.8)
              for k in range(i, j + 1)]
        aim = [(math.radians(out[k]["targetLon"] - fr.lon0) * 6371008.8 * fr.k,
                math.radians(out[k]["targetLat"] - fr.lat0) * 6371008.8) for k in range(i, j + 1)]
        rel = [math.hypot((b[0] - a[0]) - (bb[0] - aa[0]), (b[1] - a[1]) - (bb[1] - aa[1])) * FPS
               for a, b, aa, bb in zip(xy, xy[1:], aim, aim[1:])]
        self.assertLess(max(rel), CV.CAMERA_REL_MAX_MPS * 1.05)  # the camera's speed round its aim point: the planner's rule
        sp = [math.hypot(b[0] - a[0], b[1] - a[1]) * FPS for a, b in zip(xy, xy[1:])]
        self.assertLess(max(sp), TL.EXCURSION_MPS + CV.CAMERA_REL_MAX_MPS * 1.05)
        dz = [abs(out[k + 1]["altAglM"] - out[k]["altAglM"]) * FPS for k in range(i, j)]
        self.assertLess(max(dz), CV.RATE_MAX_PER_S["height"] * 1.05)

    def test_a_clock_without_excursions_lays_nothing(self):
        track = [{**r, "exc": ""} for r in self.track]
        self.assertEqual(CV.excursion_windows(track), [])
        self.assertIs(CV.lay_excursions(self.rows, track, self.pl, self.scene, ground_fn=flat_ground), self.rows)


class Narration(unittest.TestCase):
    def wav(self, path: Path, seconds=3.0):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(48000)
            w.writeframes((np.full(int(48000 * seconds), 8000, np.int16)).tobytes())
        return path

    def test_the_stops_narration_is_padded_to_the_dwell_less_the_players_hold(self):
        ex = {1: {"outS": 34.0, "holdS": 8.0, "backS": 34.0}}
        with tempfile.TemporaryDirectory() as t:
            src = self.wav(Path(t) / "n.wav")
            narr = {0: {"wav": src, "seconds": 3.0}, 1: {"wav": src, "seconds": 3.0}}
            out = WE.pad_narration(narr, ex, Path(t) / "pad")
            self.assertIs(out[0], narr[0])                                   # a stop at the road: as it was
            n = out[1]
            self.assertAlmostEqual(n["seconds"], 34 + 8 + 34 - TL.NARRATION_PAD_S, places=3)
            with wave.open(str(n["wav"])) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), np.int16)
            self.assertEqual(int(np.abs(x[:48000 * 34]).max()), 0)           # silence while the drone flies out
            self.assertGreater(int(np.abs(x[48000 * 34:48000 * 37]).mean()), 7000)   # then the speech
            self.assertEqual(int(np.abs(x[48000 * 37 + 10:]).max()), 0)      # then silence to the dwell's end

    def test_the_original_is_untouched_and_the_padded_file_is_beside_it(self):
        ex = {0: {"outS": 20.0, "holdS": 8.0, "backS": 20.0}}
        with tempfile.TemporaryDirectory() as t:
            src = self.wav(Path(t) / "n.wav")
            before = (src.read_bytes(), src.stat().st_mtime_ns)
            out = WE.pad_narration({0: {"wav": src, "seconds": 3.0}}, ex)
            padded = Path(out[0]["wav"])
            self.assertEqual(padded.parent, src.parent)
            self.assertIn(".pad-20.00-8.00-20.00", padded.name)
            self.assertEqual((src.read_bytes(), src.stat().st_mtime_ns), before)
            self.assertEqual(sorted(p.name for p in Path(t).iterdir()), sorted([src.name, padded.name]))   # no stray temp file

    def test_a_rebuild_never_pads_twice(self):
        ex = {0: {"outS": 20.0, "holdS": 8.0, "backS": 20.0}}
        with tempfile.TemporaryDirectory() as t:
            src = self.wav(Path(t) / "n.wav")
            first = WE.pad_narration({0: {"wav": src, "seconds": 3.0}}, ex)[0]
            m = Path(first["wav"]).stat().st_mtime_ns
            again = WE.pad_narration({0: {"wav": src, "seconds": 3.0}}, ex)[0]            # the same source: found, not rewritten
            self.assertEqual((again["wav"], again["seconds"], Path(again["wav"]).stat().st_mtime_ns),
                             (first["wav"], first["seconds"], m))
            twice = WE.pad_narration({0: first}, ex)[0]                                    # handed the padded file itself
            self.assertIs(twice, first)
            self.assertAlmostEqual(first["seconds"], 20 + 8 + 20 - TL.NARRATION_PAD_S, places=3)
            other = WE.pad_narration({0: {"wav": src, "seconds": 3.0}}, {0: {"outS": 30.0, "holdS": 8.0, "backS": 30.0}})[0]
            self.assertNotEqual(other["wav"], first["wav"])                                # another excursion: another file

    def test_an_unwritable_folder_falls_back_to_the_temp_folder(self):
        from unittest import mock
        ex = {0: {"outS": 20.0, "holdS": 8.0, "backS": 20.0}}
        with tempfile.TemporaryDirectory() as t:
            src = self.wav(Path(t) / "n.wav")
            real_replace = Path.replace

            def replace(self_, target):
                if Path(target).parent == src.parent:
                    raise PermissionError("read-only")
                return real_replace(self_, target)
            with mock.patch.object(Path, "replace", replace):
                out = WE.pad_narration({0: {"wav": src, "seconds": 3.0}}, ex, Path(t) / "fallback")
            self.assertEqual(Path(out[0]["wav"]).parent, Path(t) / "fallback")

    def test_excursion_stops_reads_the_clocks_dwells_and_is_empty_for_an_old_clock(self):
        import json
        with tempfile.TemporaryDirectory() as t:
            j = Path(t)
            self.assertEqual(WE.excursion_stops(j), {})
            doc = {"dwells": [{"stop": 0, "title": "a"}, {"stop": 2, "excursion": {"outS": 30.0, "backS": 30.0, "holdS": 8.0}}],
                   "samples": [{"t": 0}]}
            (j / "camera-msfs.json").write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(set(WE.excursion_stops(j)), {2})


def spur_rail():
    """A Rail as a tour built before 2026-11-30 has it: a foot spur out and back from s 1000 to 1400 (north, 200 m), the
    first stop at the spur end 12 m from its place, the second on the road. (Synthetic: the shape of Baltimore's Rail,
    none of its data.)"""
    S = []
    for s_ in range(0, 3001, 5):
        if s_ <= 1000:
            x, y, h = s_, 0, 90.0
        elif s_ <= 1200:
            x, y, h = 1000, s_ - 1000, 0.0
        elif s_ <= 1400:
            x, y, h = 1000, 1400 - s_, 180.0
        else:
            x, y, h = 1000 + (s_ - 1400), 0, 90.0
        lon, lat = to_lonlat(X0 + x, Y0 + y)
        S.append({"s": float(s_), "lat": lat, "lon": lon, "heading": h})
    lon0, lat0 = to_lonlat(X0 + 1000, Y0 + 212)
    lon1, lat1 = to_lonlat(X0 + 1700, Y0 + 5)
    return {"slug": "t", "title": "T", "samples": S,
            "stops": [{"id": "s0", "title": "A", "s": 1200.0, "lat": lat0, "lon": lon0},
                      {"id": "s1", "title": "B", "s": 2100.0, "lat": lat1, "lon": lon1}],
            "spurs": [{"s0": 1000.0, "s1": 1400.0, "stopId": "s0", "mode": "foot"}]}


class OldTours(unittest.TestCase):
    """A tour already built (a Rail with spurs) yields the same clock, the same manifest spurs and the same Review figures as
    before 2026-11-30. The expected values were taken from the code of 79d7cf7, which had no excursions."""

    def test_the_clock_is_the_same_frame_for_frame(self):
        import hashlib
        import json
        tl = TL.build(spur_rail(), [], fps=10, cruise=10.0, accel=1.0, route_clock=True, narration_s={0: 6.0, 1: 5.0})
        rows = [(round(f.t, 3), round(f.s, 3), round(f.v, 3), f.phase, f.stop, round(f.gaze_yaw, 2)) for f in tl.frames]
        ev = [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in e.items()} for e in tl.events]
        self.assertEqual(len(rows), 4494)
        self.assertEqual(round(tl.duration_s, 3), 449.4)
        self.assertEqual(hashlib.sha1(json.dumps([rows, ev]).encode()).hexdigest(), "93d3e0a41e9975003d1bc411be6c5870568a25ad")
        self.assertTrue(all(s.excursion is None for s in tl.stops))        # the stop at the spur end is 12 m from its place
        self.assertTrue(all(f.exc is None and f.aim_lat is None for f in tl.frames))
        self.assertTrue(all("excursion" not in e for e in ev))

    def test_the_spur_is_still_ridden_at_walking_pace(self):
        tl = TL.build(spur_rail(), [], fps=10, cruise=10.0, accel=1.0, route_clock=True)
        on = [f.v for f in tl.frames if 1010 <= f.s <= 1390 and f.phase == "cruise"]
        self.assertTrue(on and max(on) <= TL.SPUR_MPS + 1e-6)
        self.assertEqual(TL.spur_spans(spur_rail()), [(1000.0, 1400.0)])

    def test_the_manifest_still_carries_the_spurs_and_no_excursion_appears(self):
        src = Path(WE.__file__).read_text(encoding="utf-8")
        self.assertIn('"spurs": rail.get("spurs") or []', src)
        self.assertEqual(WE.excursion_stops(Path(tempfile.gettempdir()) / "no-such-journey"), {})
        self.assertEqual(CV.excursion_windows([{"phase": "dwell", "stop": 0}, {"phase": "dwell", "stop": 0}]), [])
        from engine import msfs
        doc = {"samples": [{"t": 0.0, "s": 0.0, "lat": 1.0, "lon": 2.0, "groundMslM": 3.0, "headingDeg": 4.0, "phase": "cruise"}]}
        self.assertNotIn("exc", msfs.chase_track_from_msfs(doc).cols)       # an old camera file: no excursion column

    def test_the_review_for_a_route_with_spurs_is_unchanged(self):
        sp = TR.spurs_of({"spurs": spur_rail()["spurs"]})
        self.assertEqual(sp, (400.0, 1))
        d = TR.drone_estimate(3000.0, 2, "ride", 10.0, *sp, backend="cesium")
        self.assertEqual([d["flightMin"], d["flightSec"], d["renderMin"], d["exportMin"], d["filmGb"], d["speedFilmsGb"]],
                         [8.1, 483.2, 48.3, 3.7, 0.52, 0.59])
        self.assertNotIn("excursions", d)
        a = TR.drone_estimate(3000.0, 2, "ride", 10.0, *sp, backend="airgpu")
        self.assertEqual([a["flightMin"], a["usd"]], [8.1, 0.74])


class Review(unittest.TestCase):
    def test_excursions_of_reads_the_built_stops(self):
        stops = [{"approach": "road"}, {"approach": "site", "siteM": 300.0, "excursionS": 68.8},
                 {"approach": "site", "siteM": 100.0, "excursionS": 0.0}, {"approach": "site", "siteM": 1300.0}]
        s, n = TR.excursions_of(stops)
        self.assertEqual(n, 2)
        self.assertAlmostEqual(s, 68.8 + TL.excursion_added_s(1300.0), places=3)
        self.assertEqual(TR.excursions_of(None), (0.0, 0))

    def test_the_estimate_adds_the_film_time_and_says_so(self):
        base = TR.drone_estimate(45400.0, 21, "ride", 10.0, backend="cesium")
        withx = TR.drone_estimate(45400.0, 21, "ride", 10.0, backend="cesium", exc_s=162.0, n_exc=3)
        self.assertAlmostEqual(withx["flightSec"] - base["flightSec"], 162.0, delta=0.2)
        self.assertEqual((withx["excursions"], withx["excursionS"]), (3, 162.0))
        self.assertGreater(withx["renderMin"], base["renderMin"])
        self.assertIn("out-and-back", withx["note"])
        self.assertNotIn("excursions", base)

    def test_review_carries_the_excursions(self):
        from tests.test_tourreview import pools
        r = TR.review(45400.0, 21, "ride", used=0, stop_at=4000, pools=pools(), exc_s=162.0, n_exc=3)
        self.assertEqual(r["drone"]["excursions"], 3)
        self.assertTrue(all(c["flightMin"] > 0 for c in r["drone"]["cruiseChoices"]))


if __name__ == "__main__":
    unittest.main()
