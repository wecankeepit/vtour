"""Chase camera v2 and its line-of-sight test (engine/chase_v2.py, engine/chase_los.py), on synthetic
routes and buildings: python -m unittest tests.test_chase_v2"""
import math
import unittest

import numpy as np

from engine import chase_v2 as V
from engine.chase_los import CAMERA_CLEARANCE_M, Frame, Scene, building_height, parse_height

LAT0, LON0 = 39.29, -76.61
F = Frame(LAT0, LON0)


def rail_from_xy(pts, step=5.0):
    """A Rail through local (x, y) metres, resampled every `step` m, headings along it."""
    pts = np.array(pts, float)
    seg = np.hypot(*np.diff(pts, axis=0).T)
    s_at = np.concatenate([[0], np.cumsum(seg)])
    out = []
    for s in np.arange(0, s_at[-1] + 1e-6, step):
        k = min(int(np.searchsorted(s_at, s, side="right")) - 1, len(seg) - 1)
        f = (s - s_at[k]) / seg[k]
        x, y = pts[k] + f * (pts[k + 1] - pts[k])
        lat, lon = F.latlon(x, y)
        d = pts[k + 1] - pts[k]
        out.append({"s": float(s), "lat": lat, "lon": lon, "heading": math.degrees(math.atan2(d[0], d[1])) % 360,
                    "groundM": 0.0, "groundEllM": 0.0})
    return {"samples": out, "slug": "test", "title": "test"}


def box(bid, x0, y0, x1, y1, height, **tags):
    ring = [F.latlon(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]
    return {"id": bid, "tags": {"height": str(height), **tags}, "outer": [[list(p) for p in ring]], "inner": []}


def scene(rail, boxes):
    n = len(rail["samples"])
    return Scene.build(rail, {"buildings": boxes, "source": "test"}, [0.0] * n, [0.0] * n)


def walk(rail, v=3.0, fps=10, dwell=None):
    """A track walking the Rail at v m/s (fps rows a second); dwell=(s, seconds) stops there."""
    S = rail["samples"]
    xs = np.array([p["s"] for p in S])
    lat = np.array([p["lat"] for p in S])
    lon = np.array([p["lon"] for p in S])
    rows, t, s = [], 0.0, 0.0
    held = 0.0
    while s <= xs[-1]:
        phase = "cruise"
        if dwell and abs(s - dwell[0]) < 1e-9 and held < dwell[1]:
            phase, held = "dwell", held + 1 / fps
        rows.append({"t": round(t, 3), "s": s, "lat": float(np.interp(s, xs, lat)), "lon": float(np.interp(s, xs, lon)),
                     "phase": phase, "stop": 0 if phase == "dwell" else None, "v": 0.0 if phase == "dwell" else v})
        t += 1 / fps
        if phase != "dwell":
            nxt = s + v / fps
            if dwell and s < dwell[0] < nxt:
                nxt = dwell[0]
            s = nxt
    return rows


class Heights(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_height("12"), 12.0)
        self.assertEqual(parse_height("12.5 m"), 12.5)
        self.assertAlmostEqual(parse_height("40 ft"), 12.192)
        self.assertIsNone(parse_height("tall"))

    def test_levels_default_and_min_height(self):
        self.assertEqual(building_height({"height": "30"}), (0.0, 30.0, "height"))
        self.assertAlmostEqual(building_height({"building:levels": "5"})[1], 16.0)
        self.assertEqual(building_height({})[2], "default")
        self.assertEqual(building_height({"height": "20", "min_height": "8"})[:2], (8.0, 20.0))


class LineOfSight(unittest.TestCase):
    def setUp(self):
        self.rail = rail_from_xy([(0, 0), (0, 400)])

    def test_a_building_between_blocks_a_low_one_does_not(self):
        sc = scene(self.rail, [box("tall", -10, 120, 10, 130, 40), box("low", -10, 140, 10, 150, 3)])
        cam, tgt = (0, 0, 90), (0, 200, 1)
        self.assertEqual(sc.blocked(cam, tgt), ["tall"])
        self.assertEqual(sc.blocked((0, 150, 90), tgt), [])

    def test_the_footprint_under_the_tourer_and_a_skywalk_overhead_are_ignored(self):
        sc = scene(self.rail, [box("arcade", -10, 190, 10, 210, 20), box("skywalk", -10, 160, 10, 165, 60, min_height="40")])
        # The sightline crosses the skywalk's footprint at 21-25 m up: under its 40 m floor.
        self.assertEqual(sc.blocked((0, 0, 90), (0, 200, 1)), [])

    def test_camera_in_or_beside_a_building(self):
        sc = scene(self.rail, [box("b", -10, 100, 10, 120, 50)])
        self.assertTrue(sc.inside((0, 110, 30)))
        self.assertTrue(sc.inside((10 + CAMERA_CLEARANCE_M - 1, 110, 30)), "within the clearance of a wall")
        self.assertFalse(sc.inside((0, 110, 50 + CAMERA_CLEARANCE_M + 1)), "well over the roof")
        self.assertFalse(sc.inside((40, 110, 30)))


class Plan(unittest.TestCase):
    fps = 10

    def run_plan(self, boxes, rail=None, **kw):
        rail = rail or rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, boxes)
        track = walk(rail, fps=self.fps, **kw)
        pl = V.plan(track, rail, sc, self.fps, log=lambda *_: None)
        rows = V.rows_from_plan(track, pl, sc)
        return rail, sc, track, pl, rows

    def rates_ok(self, rows, dt=None):
        p = np.array([r["pitchDeg"] for r in rows])
        h = np.array([r["altAglM"] for r in rows])
        a = np.array([r["azOffsetDeg"] for r in rows])
        ds = np.diff(np.array([r["s"] for r in rows]))
        for v, rate, label in ((p, V.RATE_PER_M["pitch"], "pitch"), (h, V.RATE_PER_M["height"], "height"),
                               (a, V.RATE_PER_M["az"], "az")):
            dv = np.abs(np.diff(v))
            moving = ds > 1e-6
            # each row is rounded to 0.01, which a short step (0.13 m at 8 m/s, 60 fps) cannot hide in a ratio
            self.assertTrue((dv[moving] <= rate * 1.02 * ds[moving] + 0.011).all(), label)
            self.assertLessEqual(dv[~moving].max(initial=0.0), 0.011, f"{label} holds while the tourer stands")
            if dt is not None:  # and never past the per-second ceiling
                self.assertLessEqual(dv.max() / dt, V.RATE_MAX_PER_S[label] * 1.08 + 0.011 / dt, f"{label} per second")
        if dt is not None:  # nor the camera faster than CAMERA_REL_MAX_MPS relative to the tourer (over 0.25 s)
            x, y, z = V.rel_offset(-p, h, a)
            n = max(1, int(round(0.25 / dt)))
            rel = np.sqrt((x[n:] - x[:-n]) ** 2 + (y[n:] - y[:-n]) ** 2 + (z[n:] - z[:-n]) ** 2) / (n * dt)
            self.assertLessEqual(float(rel.max(initial=0.0)), V.CAMERA_REL_MAX_MPS * 1.1, "camera speed relative to the tourer")
        self.assertTrue(((p <= V.BASE_PITCH_DEG + 1e-6) & (p >= V.STEEP_PITCH_DEG - 1e-6)).all())
        self.assertTrue(((h >= V.BASE_HEIGHT_M - 1e-6) & (h <= V.MAX_HEIGHT_M + 1e-6)).all())
        self.assertTrue((np.abs(a) <= V.MAX_AZ_DEG + 1e-6).all())

    def test_open_ground_keeps_the_base_setting_at_frame_centre(self):
        _, sc, track, _, rows = self.run_plan([])
        self.assertTrue(all(r["pitchDeg"] == -30.0 and r["altAglM"] == 90.0 and r["azOffsetDeg"] == 0.0 for r in rows))
        r = rows[50]
        self.assertAlmostEqual(r["trailM"], 90 / math.tan(math.radians(30)), places=1)
        self.assertAlmostEqual(r["headingDeg"], 0.0, delta=0.5, msg="trailing along the street, looking north")

    # The route jogs from x 40 over to x 0 at y 150-190 and runs north; the building stands on the
    # x 0 line south of the jog (y 165-175), so it is 15-50 m behind the tourer as it walks on north.
    JOG = [(40, 0), (40, 150), (0, 190), (0, 400)]

    def fixed(self, track, pl, sc):
        """What a fixed 90 m / -30 deg camera (v1's setting) sees on the same track."""
        n = len(track)
        rows = V.rows_from_plan(track, {**pl, "pitch": np.full(n, -30.0), "height": np.full(n, 90.0), "az": np.zeros(n)}, sc)
        return V.sight(rows, track, sc, step=1)

    def test_a_building_behind_the_tourer_steepens_the_pitch_and_eases_back(self):
        # 20 m tall: at -30 deg the sightline clears it only 33 m on; at -50, 16 m on.
        rail = rail_from_xy(self.JOG)
        _, sc, track, pl, rows = self.run_plan([box("b", -15, 165, 15, 175, 20)], rail=rail)
        self.assertGreater(sum(x[2] for x in self.fixed(track, pl, sc)) / self.fps, 3.0, "a fixed camera loses the tourer")
        sig = V.sight(rows, track, sc, step=1)
        self.assertLess(sum(x[2] for x in sig) / self.fps, 0.5, "v2 keeps it in sight")
        self.assertLess(min(r["pitchDeg"] for r in rows), -40)
        # Pitch does the work; a small swing bridges the 4 s the pitch takes to ramp in after the jog's
        # corner (it passes 5 m from the building, too near for an early steep camera).
        self.assertLessEqual(max(abs(r["azOffsetDeg"]) for r in rows), 15.0 + 1e-6)
        self.assertLessEqual(min(r["pitchDeg"] for r in rows), -49.9)
        self.assertEqual(rows[0]["pitchDeg"], -30.0)
        self.assertEqual(rows[-1]["pitchDeg"], -30.0)
        self.rates_ok(rows)

    def test_the_limits_are_per_metre_so_speed_does_not_change_the_plan(self):
        # A straight street with a 20 m block across it, at 2 and 2.5 m/s (under every ceiling: the 30 m/s camera
        # cap binds single steps from 3.1 m/s, and a pitch-and-azimuth step, 16 m, from 2.8): the settings along s
        # agree, so the speed does not change the plan there. At 20 m/s
        # the ceiling (15 a second) stretches each ramp over more metres, and the tourer stays in sight.
        # (Round a corner they differ a little: the trailing heading's smoothing stays per second.)
        rail = rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, [box("b", -15, 165, 15, 175, 20)])
        out = {}
        for v, fps in ((2.0, 60), (2.5, 60), (20.0, 60)):  # one frame rate: a 10 fps track alone differs 1.6 deg
            track = walk(rail, v=v, fps=fps)
            pl = V.plan(track, rail, sc, fps, log=lambda *_: None)
            rows = V.rows_from_plan(track, pl, sc)
            self.rates_ok(rows, dt=1 / fps)
            ss = np.array([r["s"] for r in rows])
            out[v] = {k: np.interp(np.arange(0, 300, 1.0), ss, [r[k] for r in rows]) for k in ("pitchDeg", "altAglM", "azOffsetDeg")}
            # the metres hidden: just past the block (s 175-188) no setting clears it
            out[v]["hidden"] = {int(round(x[1])) for x in V.sight(rows, track, sc, step=1) if x[2]}
        self.assertLessEqual(len(out[2.0]["hidden"] ^ out[2.5]["hidden"]), 2)  # (165.0 exactly: on the block's edge)
        self.assertLessEqual(len(out[2.0]["hidden"]), 16)
        for k in ("pitchDeg", "altAglM", "azOffsetDeg"):
            self.assertLess(np.abs(out[2.0][k] - out[2.5][k]).max(), 1.5, k)
        self.assertLess(out[20.0]["pitchDeg"].min(), -40, "the building still steepens the pitch at 20 m/s")
        self.assertLessEqual(len(out[20.0]["hidden"]), 20, "and hides it about as long")
        rail = rail_from_xy(self.JOG)  # round the jog's corner both keep the tourer in sight
        sc = scene(rail, [box("b", -15, 165, 15, 175, 20)])
        for v, fps in ((3.0, 10), (20.0, 60)):
            track = walk(rail, v=v, fps=fps)
            rows = V.rows_from_plan(track, V.plan(track, rail, sc, fps, log=lambda *_: None), sc)
            self.rates_ok(rows, dt=1 / fps)
            sig = V.sight(rows, track, sc, step=1)
            self.assertLess(sum(x[2] for x in sig) / len(sig), 0.03, f"{v} m/s round the jog")

    def test_sample_frames_follow_the_distance_and_skip_standing(self):
        track = [{"s": s} for s in [0, 0, 0, 0.5, 1.0, 1.6, 1.6, 1.6, 2.0, 2.9, 3.3]]
        rows, at = V.sample_frames(track, 1.5, 0)
        self.assertEqual(at, [0.0, 1.5, 3.0, 3.3])
        self.assertEqual(rows, [0, 5, 9, 10])  # the nearest row, the first of a standing run

    def test_a_grid_step_moves_the_camera_this_far_relative_to_the_tourer(self):
        P, H, A = V.grid()
        disp = V.step_displacement(P, H, A)
        k = V.NEIGHBOURS.index((1, 0, 0))  # one pitch step steeper, into each cell
        i32 = int(np.argmin(np.abs(P - 32.5)))
        self.assertAlmostEqual(float(disp[k, i32, 0, int(np.argmin(np.abs(A)))]), 90 / math.tan(math.radians(30))
                               - 90 / math.tan(math.radians(32.5)), places=6)  # 14.6 m at the base height
        self.assertTrue(np.isinf(disp[k, 0]).all(), "no step into the shallowest pitch from shallower")
        self.assertAlmostEqual(float(disp[V.NEIGHBOURS.index((0, 1, 0)), 0, 1, int(np.argmin(np.abs(A)))]),
                               math.hypot(2.5, 2.5 / math.tan(math.radians(30))), places=6)

    def test_above_3_m_s_the_samples_are_half_a_second_apart(self):
        # 0.487 s: a pitch step at -30 deg moves the camera 14.6 m, 30 m/s at most (tighter than 15 a second)
        m = V.min_sample_s()
        self.assertAlmostEqual(m, 14.6 / V.CAMERA_REL_MAX_MPS, delta=0.004)
        for v, step in ((2.0, 1.5), (3.0, 1.5), (10.0, 10.0 * m), (20.0, 20.0 * m)):
            track = [{"s": k * v / 60, "t": k / 60} for k in range(600)]
            _, at = V.sample_frames(track)
            d = np.diff(at)[:-1]
            self.assertGreaterEqual(float(d.min()), step - 1e-6, msg=v)  # at least the step (rows are 1/60 s apart)
            self.assertLessEqual(float(d.max()), step + v / 60 + 1e-6, msg=v)

    def test_a_stop_left_at_speed_keeps_the_ceiling(self):
        # A gap crossing leaves a stop at 20 m/s at once (Canton's turnaround, 2026-11-18): the steps after the
        # dwell are timed from the departure, not across the dwell, and the route's end takes the place of a
        # sample it follows too closely.
        tr, t = [], 0.0
        for k in range(31):
            tr.append({"s": k * 20 / 60, "t": t}); t += 1 / 60
        for _ in range(120):
            tr.append({"s": 10.0, "t": t}); t += 1 / 60
        for k in range(1, 60):
            tr.append({"s": 10 + k * 20 / 60, "t": t}); t += 1 / 60
        rows, at = V.sample_frames(tr)
        dt = np.diff([tr[i]["t"] for i in rows])
        self.assertGreaterEqual(float(dt.min()), V.min_sample_s() - 1e-6)
        self.assertIn(10.0, at)
        self.assertEqual(at[-1], tr[-1]["s"])

    def test_the_no_building_shortcut_gives_the_same_costs_and_plan(self):
        # sample_costs skips the rays where no building is within the camera's reach of the tourer: on the jog's
        # tower scene (rows far from it and near it) the costs are the full computation's, and so is the plan.
        rail = rail_from_xy(self.JOG + [(0, 900)])
        sc = scene(rail, [box("tower", -8, 165, 8, 175, 60)])
        track = walk(rail, fps=self.fps)
        heads = V.smooth_heading(V.travel_headings(track, rail), self.fps)
        poser = V.Poser(sc, track, heads)
        P, H, A = V.grid()
        far = 0
        for i in range(0, len(track), 37):
            fast, full = V.sample_costs(poser, i, P, H, A), V.sample_costs(poser, i, P, H, A, fast=False)
            np.testing.assert_array_equal(fast, full)
            far += track[i]["s"] > 600
        self.assertGreater(far, 3, "rows beyond the tower's reach were checked")
        pl = V.plan(track, rail, sc, self.fps, log=lambda *_: None)
        orig = V.sample_costs
        try:
            V.sample_costs = lambda poser, i, P, H, A: orig(poser, i, P, H, A, fast=False)
            pl_full = V.plan(track, rail, sc, self.fps, log=lambda *_: None)
        finally:
            V.sample_costs = orig
        for k in ("pitch", "height", "az"):
            np.testing.assert_allclose(pl[k], pl_full[k])

    def test_a_building_behind_the_start_is_cleared_from_the_first_frame(self):
        # The tourer stands at s 0 through the title hold; a 20 m block 15-25 m behind it hides it from the base
        # setting. The first sample may start steep, so it is in sight from the start.
        rail = rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, [box("b", -15, -25, 15, -15, 20)])
        track = [{**r, "t": r["t"] + 4.0} for r in walk(rail, fps=self.fps)]
        hold = [{**track[0], "t": k / self.fps, "phase": "title", "v": 0.0} for k in range(4 * self.fps)]
        track = hold + track
        rows = V.rows_from_plan(track, V.plan(track, rail, sc, self.fps, log=lambda *_: None), sc)
        sig = V.sight(rows, track, sc, step=1)
        self.assertEqual(sum(x[2] for x in sig[: 6 * self.fps]), 0, "in sight through the title hold and the start")
        self.assertLess(rows[0]["pitchDeg"], -40)
        self.rates_ok(rows)

    def test_a_tower_needs_the_azimuth_and_the_camera_never_enters_it(self):
        # 60 m tall and 16 m wide: -50 deg clears it only 49 m on; swinging 35 deg off the street clears it.
        rail = rail_from_xy(self.JOG)
        _, sc, track, pl, rows = self.run_plan([box("tower", -8, 165, 8, 175, 60)], rail=rail)
        self.assertGreater(sum(x[2] for x in self.fixed(track, pl, sc)) / self.fps, 5.0)
        self.assertTrue(any(abs(r["azOffsetDeg"]) > 4 for r in rows))
        sig = V.sight(rows, track, sc, step=1)
        self.assertFalse(any(x[3] for x in sig), "never in a building")
        hidden = sum(x[2] for x in sig) / self.fps
        self.assertLess(hidden, 1.0, f"{hidden} s hidden")
        self.rates_ok(rows)

    def test_a_dwell_keeps_trailing_from_the_approach_to_the_departure(self):
        rail = rail_from_xy([(0, 0), (0, 200), (200, 200)])  # north, then east at s 200
        track = walk(rail, fps=self.fps, dwell=(200.0, 20.0))
        heads = V.travel_headings(track, rail)
        dw = [h for r, h in zip(track, heads) if r["phase"] == "dwell"]
        self.assertAlmostEqual(dw[0], 0.0, delta=1)
        self.assertAlmostEqual(dw[-1], 90.0, delta=1)
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(dw, dw[1:])), "eases one way")
        self.assertAlmostEqual(dw[len(dw) // 2], 45.0, delta=2)


class Hairpin(unittest.TestCase):
    """A hairpin at ride speed: the trail's heading turns no faster than keeps the camera within CAMERA_REL_MAX_MPS
    of the tourer (the Kardamyli ride's Leuktron and Christeas bends swung it at 54-60 m/s, 2026-11-19)."""

    def test_a_hairpin_at_10_m_s_keeps_the_camera_within_30_m_s_of_the_tourer(self):
        from engine.msfs import smooth_heading
        fps = 10
        rail = rail_from_xy([(0, 0), (0, 300), (20, 300), (20, 0)])  # up, a 20 m hairpin, back down
        sc = scene(rail, [])
        track = walk(rail, v=10.0, fps=fps)
        pl = V.plan(track, rail, sc, fps, log=lambda *_: None)
        rows = V.rows_from_plan(track, pl, sc)
        trail = pl["height"] / np.tan(np.radians(-pl["pitch"]))
        old = np.degrees(np.abs(np.diff(np.unwrap(np.radians(smooth_heading(V.travel_headings(track, rail), fps)))))) * fps
        self.assertGreater(float(old.max()) * math.radians(1) * float(trail.min()), 40.0, "the old cap broke the rule here")
        new = np.degrees(np.abs(np.diff(np.unwrap(np.radians(pl["heads"]))))) * fps
        self.assertLessEqual(float(new.max()), V.RATE_MAX_PER_S["az"] + 1e-6)
        cam = np.array([(*sc.frame.xy(r["lat"], r["lon"]), r["altEllipsoidM"]) for r in rows])
        tr = np.array([(*sc.frame.xy(r["lat"], r["lon"]), 0.0) for r in track])
        rel = cam - tr
        v = np.linalg.norm(rel[3:] - rel[:-3], axis=1) / (3 / fps)
        self.assertLessEqual(float(v.max()), V.CAMERA_REL_MAX_MPS * 1.03)
        self.assertEqual(pl["passes"], 1)


class PaceHeights(unittest.TestCase):
    """The camera lower and closer at walking pace (2026-11-21): 60 m at 3 m/s to 90 m at 10 m/s."""

    def test_the_base_height_follows_the_pace(self):
        self.assertEqual((V.base_height_for(3.0), V.base_height_for(6.5), V.base_height_for(10.0), V.base_height_for(25.0)),
                         (60.0, 75.0, 90.0, 90.0))
        self.assertEqual(V.base_height_for(None), 90.0)

    def test_a_walk_paced_plan_trails_lower_and_closer_and_the_module_is_restored(self):
        rail = rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, [])
        track = walk(rail, v=3.0, fps=10)
        with V.camera_heights(V.base_height_for(3.0)):
            self.assertEqual((V.BASE_HEIGHT_M, V.MAX_HEIGHT_M, V.SHOT_HEIGHT[0], V.SHOT_HEIGHT[-1]), (60.0, 120.0, 60.0, 120.0))
            pl = V.plan(track, rail, sc, 10, log=lambda *_: None)
            rows = V.rows_from_plan(track, pl, sc)
        self.assertAlmostEqual(rows[len(rows) // 2]["altAglM"], 60.0, places=1)
        self.assertAlmostEqual(rows[len(rows) // 2]["trailM"], 60.0 / math.tan(math.radians(30)), delta=0.5)
        self.assertEqual((V.BASE_HEIGHT_M, V.MAX_HEIGHT_M, V.SHOT_HEIGHT[0]), (90.0, 150.0, 90.0))


class Framing(unittest.TestCase):
    """A stop's place, the dwell's subject (2026-11-19): a shot of it when the tour stands short of it."""
    fps = 10

    @staticmethod
    def flat(points):
        return [{"ellipsoid": 0.0, "elevation": 0.0, "geoid": 0.0} for _ in points]

    def fly(self, place_xy, boxes=()):
        self.rail = rail_from_xy([(0, 0), (0, 400)])  # due north; the tourer stands 20 s at s 200
        self.sc = scene(self.rail, list(boxes))
        self.track = walk(self.rail, fps=self.fps, dwell=(200.0, 20.0))
        places = {0: F.latlon(*place_xy)} if place_xy else None
        self.pl = V.plan(self.track, self.rail, self.sc, self.fps, log=lambda *_: None, places=places, ground_fn=self.flat)
        self.rows = V.rows_from_plan(self.track, self.pl, self.sc)
        self.rep = V.framing_report(self.rows, self.track, self.sc, self.pl, ground_fn=self.flat)

    def dwell(self):
        return [k for k, r in enumerate(self.track) if r["phase"] == "dwell"]

    def test_the_frame_projection(self):
        cam = (0.0, -90 / math.tan(math.radians(30)), 90.0)  # the base setting behind a tourer at the origin
        x, y = V.frame_xy(cam, 0.0, -30.0, (0.0, 0.0, 0.0))
        self.assertAlmostEqual(float(x), 0.0, places=6)
        self.assertAlmostEqual(float(y), 0.0, places=3)  # the tourer at frame centre
        x, y = V.frame_xy(cam, 0.0, -30.0, (0.0, 100.0, 5.0))
        self.assertTrue(0 < float(y) < 1 and abs(float(x)) < 1e-9, "a point beyond the tourer: the upper half")
        self.assertGreater(float(V.frame_xy(cam, 0.0, -30.0, (40.0, 0.0, 0.0))[0]), 0, "east of a northward view: right")
        self.assertTrue(np.isnan(V.frame_xy(cam, 0.0, -30.0, (0.0, -400.0, 0.0))[0]), "behind the camera")
        self.assertAlmostEqual(V.FRAME_HFOV_DEG, 72.04, places=1)
        self.assertAlmostEqual(V.FRAME_VFOV_DEG, 44.48, places=1)

    def test_a_place_300_m_off_is_the_dwells_subject_with_the_tourer_in_frame(self):
        self.fly((-300.0, 200.0))
        sh = self.pl["shots"][0]
        self.assertAlmostEqual(sh["reachM"], 300.0, delta=1)
        rep = self.rep[0]
        self.assertEqual(rep["subject"], "place")
        for f in rep["frame"]:
            self.assertAlmostEqual(f["place"]["fx"], 0.5, delta=0.01)  # the place's ground point at frame centre
            self.assertAlmostEqual(f["place"]["fy"], 0.5, delta=0.01)
            self.assertTrue(f["tourer"]["inFrame"], "300 m allows the tourer in frame too")
        self.assertTrue(sh["tourerIn"] and sh["sightClear"])
        d = self.dwell()
        for key in ("headingDeg", "pitchDeg", "altAglM"):
            vals = [self.rows[k][key] for k in d]
            self.assertLess(max(vals) - min(vals), 0.05, f"{key} holds through the dwell")
        # Before and well after the shot: the planned trail, the tourer at frame centre.
        k0 = next(k for k in range(d[0]) if self.track[k]["t"] >= self.track[d[0]]["t"] - sh["inS"]) - 5
        self.assertAlmostEqual(self.rows[k0]["targetLat"], self.track[k0]["lat"], places=6)
        k1 = next(k for k in range(d[-1], len(self.track)) if self.track[k]["t"] > self.track[d[-1]]["t"] + sh["outS"]) + 5
        self.assertAlmostEqual(self.rows[k1]["targetLon"], self.track[k1]["lon"], places=6)

    def test_the_shots_transitions_keep_the_planners_limits(self):
        self.fly((-300.0, 200.0))
        dt = 1 / self.fps
        h = np.unwrap(np.radians([r["headingDeg"] for r in self.rows]))
        self.assertLessEqual(float(np.degrees(np.abs(np.diff(h))).max()) / dt, V.RATE_MAX_PER_S["az"] * 1.1)
        p = np.array([r["pitchDeg"] for r in self.rows])
        self.assertLessEqual(float(np.abs(np.diff(p)).max()) / dt, V.RATE_MAX_PER_S["pitch"] * 1.1)
        cam = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), r["altEllipsoidM"]) for r in self.rows])
        tr = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), 0.0) for r in self.track])
        rel = cam - tr
        n = 5
        v = np.linalg.norm(rel[n:] - rel[:-n], axis=1) / (n * dt)
        self.assertLessEqual(float(v.max()), V.CAMERA_REL_MAX_MPS * 1.05, "the camera relative to the tourer")

    def test_a_shot_nearly_opposite_the_trail_turns_one_way_within_the_limits(self):
        # The Kardamyli Leuktron case: the shot looks 185 deg round from the trail and the route turns at the stop,
        # so the short way round flips sides during the transitions unless it is held to one way.
        from unittest import mock
        shot = {"viewDeg": 185.0, "steepDeg": 30.0, "heightM": 120.0, "tourerIn": True, "sightClear": True, "terrain": "clear"}
        self.rail = rail_from_xy([(0, 0), (0, 200), (200, 200)])
        self.sc = scene(self.rail, [])
        self.track = walk(self.rail, fps=self.fps, dwell=(200.0, 20.0))
        with mock.patch.object(V, "choose_shot", return_value=shot):
            self.pl = V.plan(self.track, self.rail, self.sc, self.fps, log=lambda *_: None,
                             places={0: F.latlon(-300.0, 200.0)}, ground_fn=self.flat)
        self.rows = V.rows_from_plan(self.track, self.pl, self.sc)
        dt = 1 / self.fps
        h = np.unwrap(np.radians([r["headingDeg"] for r in self.rows]))
        self.assertLessEqual(float(np.degrees(np.abs(np.diff(h))).max()) / dt, V.RATE_MAX_PER_S["az"] * 1.1)
        cam = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), r["altEllipsoidM"]) for r in self.rows])
        tr = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), 0.0) for r in self.track])
        rel = cam - tr
        v = np.linalg.norm(rel[5:] - rel[:-5], axis=1) / (5 * dt)
        self.assertLessEqual(float(v.max()), V.CAMERA_REL_MAX_MPS * 1.05)
        d = [k for k, r in enumerate(self.track) if r["phase"] == "dwell"]
        self.assertAlmostEqual(self.rows[d[len(d) // 2]]["headingDeg"], 185.0, delta=0.5)
        self.assertLessEqual(self.pl["shots"][0]["excess"], 1.0)

    def test_a_transition_is_timed_by_trying_it(self):
        # Whatever the first estimate (here cut to 0.3 s), each transition is found by laying it: the shortest that
        # keeps the camera within 30 m/s of the tourer.
        self.fly((-300.0, 200.0))
        sh = self.pl["shots"][0]
        sh["inS"] = sh["outS"] = 0.3
        self.rows = V.rows_from_plan(self.track, self.pl, self.sc)
        self.assertGreater(min(sh["inS"], sh["outS"]), 2.0)
        self.assertLessEqual(sh["relPeakMps"], V.CAMERA_REL_MAX_MPS * 1.01)
        self.assertNotEqual(sh.get("stretched"), "limit")
        dt = 1 / self.fps
        cam = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), r["altEllipsoidM"]) for r in self.rows])
        tr = np.array([(*self.sc.frame.xy(r["lat"], r["lon"]), 0.0) for r in self.track])
        rel = cam - tr
        v = np.linalg.norm(rel[3:] - rel[:-3], axis=1) / (3 * dt)
        self.assertLessEqual(float(v.max()), V.CAMERA_REL_MAX_MPS * 1.05)

    def test_a_tower_beside_the_place_is_not_looked_through(self):
        # In the open the cheapest shot looks north-east (view 50: the least turn from the trail with the tourer in
        # frame); a 140 m tower 70 m south-west of the place stands in that sightline.
        self.fly((-300.0, 200.0))
        self.assertEqual(self.pl["shots"][0]["viewDeg"], 50.0)
        tower = box("t", -370.0, 130.0, -330.0, 170.0, 140.0)
        self.fly((-300.0, 200.0), [tower])
        sh = self.pl["shots"][0]
        self.assertTrue(sh["sightClear"])
        self.assertNotEqual(sh["viewDeg"], 50.0)
        pc = sh["place"]
        dx, dy, dz = V._offset(sh["viewDeg"], sh["steepDeg"], sh["heightM"])
        self.assertFalse(self.sc.blocked((pc["x"] + dx, pc["y"] + dy, dz), (pc["x"], pc["y"], pc["z"])))

    def test_a_place_at_the_standing_point_keeps_the_tourer_centred(self):
        self.fly((15.0, 205.0))
        self.assertIsNone(self.pl["shots"][0])
        rep = self.rep[0]
        self.assertEqual(rep["subject"], "tourer")
        self.assertTrue(all(f["place"]["inFrame"] and abs(f["tourer"]["fx"] - 0.5) < 0.01 for f in rep["frame"]))

    def test_terrain_under_the_shots_sightline(self):
        self.fly(None)
        hill = lambda pts: [{"ellipsoid": 200.0} for _ in pts]  # noqa: E731
        self.assertFalse(V._terrain_clear(self.sc, (0.0, 0.0, 150.0), (300.0, 0.0, 5.0), hill))
        self.assertTrue(V._terrain_clear(self.sc, (0.0, 0.0, 150.0), (300.0, 0.0, 5.0), self.flat))
        self.assertIsNone(V._terrain_clear(self.sc, (0.0, 0.0, 150.0), (300.0, 0.0, 5.0), lambda pts: [None] * len(pts)))

    def test_without_places_nothing_changes(self):
        self.fly(None)
        self.assertEqual(self.pl["shots"], {})
        self.assertEqual(self.rep, [])


class FirstHit(unittest.TestCase):
    def test_first_hit_agrees_with_the_segment_test(self):
        # The DP's per-ray test (where the line from the tourer first enters a building) and the
        # segment test give the same answer for cameras along it, nearer and further than the wall.
        rail = rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, [box("a", -20, 150, 20, 160, 30), box("b", 25, 120, 45, 140, 80), box("c", -60, 100, -30, 130, 15)])
        tgt = (0.0, 200.0, 1.0)
        rng = np.random.default_rng(1)
        for _ in range(200):
            bearing = rng.uniform(150, 230)
            pitch = rng.uniform(-50, -30)
            r = rng.uniform(5, 260)
            k = math.tan(math.radians(-pitch))
            b = math.radians(bearing)
            cam = (r * math.sin(b), 200 + r * math.cos(b), 1.0 + r * k)
            hit = sc.first_hit(tgt, bearing, pitch, 300.0)
            self.assertEqual(r > hit, bool(sc.blocked(cam, tgt)), (bearing, pitch, r, hit))

    def test_a_higher_camera_never_clears_a_sightline(self):
        rail = rail_from_xy([(0, 0), (0, 400)])
        sc = scene(rail, [box("a", -20, 150, 20, 160, 30)])
        hit = sc.first_hit((0, 200, 1), 180.0, -30.0, 400.0)
        self.assertAlmostEqual(hit, 40.0, places=3)  # enters the wall's far face, 40 m back
        for h in (90.0, 120.0, 150.0):
            d = h / math.tan(math.radians(30))
            self.assertTrue(d > hit and sc.blocked((0, 200 - d, 1 + h), (0, 200, 1)))


class Bridge(unittest.TestCase):
    def test_v2_rows_round_trip_through_the_bridge_file(self):
        import json

        from engine.msfs import bridge_doc
        rail = rail_from_xy(Plan.JOG)
        sc = scene(rail, [box("tower", -8, 165, 8, 175, 60)])
        track = walk(rail, fps=30)
        pl = V.plan(track, rail, sc, 30, log=lambda *_: None)
        rows = V.rows_from_plan(track, pl, sc)
        text = json.dumps(bridge_doc(rows, 30), separators=(",", ":"))
        self.assertNotIn(" ", text[:200], "compact separators")
        doc = json.loads(text)
        self.assertEqual((doc["version"], doc["fps"], len(doc["samples"])), (1, 30, len(rows)))
        self.assertEqual(list(doc["samples"][0]), ["t", "lat", "lon", "alt_m", "heading_deg", "pitch_deg", "bank_deg", "fov_deg"])
        for r, b in zip(rows, doc["samples"]):
            self.assertEqual((b["t"], b["lat"], b["lon"], b["alt_m"], b["heading_deg"], b["pitch_deg"]),
                             (r["t"], r["lat"], r["lon"], r["altMslM"], r["headingDeg"], r["pitchDeg"]))
            self.assertEqual((b["bank_deg"], b["fov_deg"]), (0.0, 60.0))
        ts = [b["t"] for b in doc["samples"]]
        self.assertTrue(all(b > a for a, b in zip(ts, ts[1:])), "t rises strictly, as the bridge checks")
        self.assertTrue(any(b["pitch_deg"] < -31 for b in doc["samples"]), "v2's varying pitch carried through")

    def test_a_repeated_time_is_refused(self):
        from engine.msfs import bridge_doc
        r = {"t": 0.0, "lat": 39.0, "lon": -76.0, "altMslM": 100.0, "headingDeg": 0.0, "pitchDeg": -30.0, "rollDeg": 0.0}
        with self.assertRaises(ValueError):
            bridge_doc([r, dict(r)], 30)





class OsmChunksTest(unittest.TestCase):
    def test_buildings_are_fetched_in_corridor_chunks(self):
        """One bounded query per ~400 m of route, one at a time; duplicates merged; a failing chunk split in two."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        import engine.chase_los as cl

        lat = [39.28 + i * 50 / 111195.0 for i in range(41)]  # 2 km due north in 50 m samples
        rail = {"samples": [{"lat": a, "lon": -76.6} for a in lat]}
        chunks = cl.corridor_chunks(lat, [-76.6] * len(lat))
        self.assertEqual(len(chunks), 5)
        self.assertEqual((chunks[0][0], chunks[-1][1]), (0, 40))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(chunks, chunks[1:])), "consecutive chunks share their end sample")
        calls = []

        def fake(bbox):
            calls.append(bbox)
            if len(calls) == 2:
                raise RuntimeError("Overpass: runtime error: Query timed out")
            way = {"type": "way", "id": 1, "tags": {"building": "yes", "height": "12"},
                   "geometry": [{"lat": 39.28, "lon": -76.6}, {"lat": 39.2801, "lon": -76.6}, {"lat": 39.2801, "lon": -76.5999}]}
            return [way, {**way, "id": len(calls) + 100}]

        # (a dense town: every query finds plenty, so no chunks are merged)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cl, "_query", fake),                 mock.patch.object(cl, "SPARSE_ELEMENTS", 0):
            doc = cl.fetch_osm_buildings(rail, Path(d) / "b.json")
        self.assertEqual(len(calls), 5 + 2, "the failed chunk went again as two halves")
        self.assertTrue(all(b[2] - b[0] < 0.02 for b in calls), "each query is a corridor piece, not the whole route")
        ids = [b["id"] for b in doc["buildings"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("w1", ids)
        s_, w_, n_, e_ = map(float, doc["bbox"].split(","))
        self.assertTrue(s_ < lat[0] and n_ > lat[-1], "the cached bbox is still the whole corridor's")
        self.assertIn("[timeout:25]", doc["query"])

    def test_empty_country_is_queried_in_growing_pieces(self):
        """Each query costs ~2.4 s whatever its size: where it finds little the next takes twice the chunks (up to
        MAX_MERGE), and one that finds plenty drops back to a single chunk."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        import engine.chase_los as cl

        lat = [39.28 + i * 50 / 111195.0 for i in range(161)]  # 8 km in 50 m samples: 20 chunks
        rail = {"samples": [{"lat": a, "lon": -76.6} for a in lat]}
        n = len(cl.corridor_chunks(lat, [-76.6] * len(lat)))
        self.assertEqual(n, 20)
        spans = []

        def fake(bbox):
            spans.append(bbox[2] - bbox[0])
            k = len(spans)
            way = {"type": "way", "tags": {"building": "yes"}, "geometry": [{"lat": 39.28, "lon": -76.6}] * 3}
            many = 300 if k == 4 else 1  # the fourth query reaches a town
            return [{**way, "id": k * 1000 + j} for j in range(many)]

        with tempfile.TemporaryDirectory() as d, mock.patch.object(cl, "_query", fake):
            cl.fetch_osm_buildings(rail, Path(d) / "b.json")
        # chunks taken per query: 1, 2, 4, 8 (the town), then 1, 2, 2 (the last two of 20)
        self.assertEqual(len(spans), 7)
        # (each box is padded PAD_M at both ends: one chunk is 0.4 + 0.9 km tall, eight are 3.2 + 0.9)
        self.assertAlmostEqual(spans[3] / spans[0], (8 * 400 + 900) / (400 + 900), delta=0.3, msg="eight chunks")
        self.assertAlmostEqual(spans[4], spans[0], delta=spans[0] * 0.1, msg="after the town, one chunk again")


class RailGround(unittest.TestCase):
    def test_terrain_every_20_m_linear_between(self):
        from engine.chase_los import rail_ground
        S = [{"s": float(k), "lat": 39.0 + k * 1e-5, "lon": -76.0, "groundM": 0.0, "groundEllM": 0.0}
             for k in range(0, 101, 5)]  # 100 m in 5 m samples
        asked = []

        def heights(pts):
            asked.extend(pts)
            return [None if abs(lat - (39.0 + 40e-5)) < 1e-9 else {"ellipsoid": (lat - 39.0) * 1e5 + 10.0,
                                                                   "elevation": (lat - 39.0) * 1e5}
                    for lat, _ in pts]
        ell, msl = rail_ground(S, heights)
        self.assertEqual(len(asked), 6, "s 0, 20, 40, 60, 80, 100")
        self.assertAlmostEqual(ell[1], 15.0)  # s 5: between 10 (s 0) and 30 (s 20)
        self.assertAlmostEqual(msl[-1], 100.0)
        self.assertAlmostEqual(ell[8], 0.0, msg="s 40 unanswered: the Rail's own ground there")


if __name__ == "__main__":
    unittest.main()
