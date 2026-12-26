"""The MSFS chase-camera and ladder paths (engine/msfs.py): python -m unittest tests.test_msfs_chase"""
import math
import unittest

from engine import msfs as M

R = 6371008.8


def north_rail(length=2000.0, step=5.0, lat0=39.29, lon0=-76.61, ground=20.0):
    """A straight Rail running north."""
    n = int(length / step) + 1
    return {"samples": [{"s": k * step, "lat": lat0 + math.degrees(k * step / R), "lon": lon0, "heading": 0.0,
                         "groundM": ground} for k in range(n)], "heightDatum": {"geoidOffsetM": -33.0}}


def enu(lat0, lon0, lat, lon):
    k = math.cos(math.radians(lat0))
    return math.radians(lon - lon0) * R * k, math.radians(lat - lat0) * R


def aim_error_deg(row, target_ground):
    """Angle between the camera's look (heading, pitch) and the line to the tourer's ground point."""
    e, n = enu(row["lat"], row["lon"], row["targetLat"], row["targetLon"])
    u = target_ground - row["altMslM"]
    h, p = math.radians(row["headingDeg"]), math.radians(row["pitchDeg"])
    f = (math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p))
    d = math.sqrt(e * e + n * n + u * u)
    c = (f[0] * e + f[1] * n + f[2] * u) / d
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def track_north(seconds=10.0, fps=30, v=3.0, turn_at=None):
    """A tourer walking north at v m/s; with turn_at, its heading snaps to east at that time."""
    out = []
    lat, lon = 39.29, -76.61
    for k in range(int(seconds * fps)):
        t = k / fps
        east = turn_at is not None and t >= turn_at
        out.append({"t": t, "s": v * t, "lat": lat, "lon": lon, "ground": 20.0, "heading": 90.0 if east else 0.0,
                    "phase": "cruise", "stop": None, "v": v})
        h = math.radians(90.0 if east else 0.0)
        lat += math.degrees(v / fps * math.cos(h) / R)
        lon += math.degrees(v / fps * math.sin(h) / (R * math.cos(math.radians(lat))))
    return out


class Chase(unittest.TestCase):
    def test_trail_and_pitch_range(self):
        self.assertAlmostEqual(M.trail_m(90, -40), 90 / math.tan(math.radians(40)), places=6)
        self.assertAlmostEqual(M.trail_m(90, -45), 90.0, places=6)
        for ok in (-25, -40, -50):
            self.assertEqual(M.check_pitch(ok), ok)
        for bad in (-20, -51, -90, 10):
            with self.assertRaises(ValueError):
                M.check_pitch(bad)

    def test_camera_trails_behind_and_aims_at_the_tourer(self):
        rows = M.chase_rows(track_north(), height=90, pitch=-40, fps=30, geoid=-33.0)
        r = rows[150]
        e, n = enu(r["targetLat"], r["targetLon"], r["lat"], r["lon"])
        self.assertAlmostEqual(n, -M.trail_m(90, -40), delta=0.2)   # south of the tourer, walking north
        self.assertAlmostEqual(e, 0.0, delta=0.2)
        self.assertEqual(r["altMslM"], 110.0)
        self.assertEqual(r["altEllipsoidM"], 77.0)
        self.assertAlmostEqual(r["pitchDeg"], -40.0, places=1)
        self.assertLess(aim_error_deg(r, 20.0), 0.1)                  # the tourer is at the frame's centre
        self.assertEqual(r["s"], round(3.0 * 150 / 30, 2))            # s is the tourer's

    def test_corners_swing_gently_and_stay_centred(self):
        fps = 30
        rows = M.chase_rows(track_north(seconds=14, turn_at=5.0), height=90, pitch=-40, fps=fps)
        heads = [r["headingDeg"] for r in rows]
        steps = [abs(((b - a + 540) % 360) - 180) for a, b in zip(heads, heads[1:])]
        # The look turns, but no faster than the rate limit (plus a little for the aim's own geometry).
        self.assertLess(max(steps), M.CHASE_HEADING_MAX_DPS / fps + 0.5)
        self.assertGreater(abs(((heads[-1] - heads[0] + 540) % 360) - 180), 60)
        self.assertTrue(all(aim_error_deg(r, 20.0) < 0.1 for r in rows))
        self.assertTrue(all(abs(r["pitchDeg"] + 40) < 0.01 for r in rows))

    def test_built_from_a_flown_path_keeps_its_clock(self):
        base = M.chase_rows(track_north(seconds=4), height=120, pitch=-30, fps=30, smooth=False)
        # A camera-msfs.json-like doc: its 1x camera sits over the tourer.
        doc = {"samples": [{**r, "lat": r["targetLat"], "lon": r["targetLon"], "groundMslM": 20.0, "phase": "cruise",
                            "stop": None} for r in base]}
        rows = M.chase_rows(M.chase_track_from_msfs(doc), fps=30)
        self.assertEqual([r["t"] for r in rows], [r["t"] for r in doc["samples"]])
        self.assertEqual([r["s"] for r in rows], [r["s"] for r in doc["samples"]])
        self.assertTrue(all(aim_error_deg(r, 20.0) < 0.1 for r in rows))

    def test_never_straight_down(self):
        with self.assertRaises(ValueError):
            M.chase_rows(track_north(seconds=1), height=90, pitch=-89)


class Ladder(unittest.TestCase):
    def test_six_labelled_passes_over_the_block(self):
        rows, passes = M.ladder_track(north_rail(), fps=30)
        self.assertEqual([p["label"] for p in passes], ["h60-p30", "h60-p45", "h90-p30", "h90-p45", "h120-p30", "h120-p45"])
        for p in passes:
            pr = [r for r in rows if r["pass"] == p["label"]]
            self.assertAlmostEqual(pr[0]["s"], 1100.0)
            self.assertAlmostEqual(pr[-1]["s"], 1200.0)
            self.assertAlmostEqual(p["t1"] - p["t0"], M.LADDER["holdS"] + M.LADDER["passS"], places=2)
            self.assertTrue(all(r["altAglM"] == p["heightAglM"] for r in pr))
            self.assertTrue(all(abs(r["pitchDeg"] - p["pitchDeg"]) < 0.01 for r in pr))
        ts = [r["t"] for r in rows]
        self.assertTrue(all(b > a for a, b in zip(ts, ts[1:])), "one clock, rising")


if __name__ == "__main__":
    unittest.main()
