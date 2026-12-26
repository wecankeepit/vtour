"""The drone track's sView (engine/webexport.py view_centre_s): continuous, monotone, and at a stop where the tour
stands. python -m unittest tests.test_drone_sview"""
import math
import unittest

import numpy as np

from engine import webexport as WE

M_PER_DEG = 6371008.8 * math.pi / 180
LAT0, LON0 = 39.29, -76.61
FPS, MPS, AGL, PITCH = 30, 1.4, 90.0, -30.0
LEAD = AGL / math.tan(math.radians(-PITCH))  # the chase camera sits this far behind the tourer


def straight_rail(length=500.0, step=5.0):
    return {"samples": [{"s": s, "lat": LAT0 + s / M_PER_DEG, "lon": LON0} for s in np.arange(0.0, length + step / 2, step)]}


def hairpin_rail(leg=200.0, gap=8.0, step=5.0):
    """Out north, a short turn east, back south 8 m from the outbound leg (a turnaround like Canton's end)."""
    k = math.cos(math.radians(LAT0))
    pts, s = [], 0.0
    for y in np.arange(0.0, leg + 0.1, step):
        pts.append((y, 0.0))
    for x in np.arange(step, gap + 0.1, step if gap >= step else gap):
        pts.append((leg, x))
    pts.append((leg, gap))
    for y in np.arange(leg - step, -0.1, -step):
        pts.append((y, gap))
    out = []
    for i, (y, x) in enumerate(pts):
        if i:
            s += math.hypot(y - pts[i - 1][0], x - pts[i - 1][1])
        out.append({"s": s, "lat": LAT0 + y / M_PER_DEG, "lon": LON0 + x / (M_PER_DEG * k)})
    return {"samples": out}


def at(rail, s):
    S = rail["samples"]
    ss = [p["s"] for p in S]
    i = min(max(int(np.searchsorted(ss, s)) - 1, 0), len(S) - 2)
    f = (s - ss[i]) / max(ss[i + 1] - ss[i], 1e-9)
    lat = S[i]["lat"] + f * (S[i + 1]["lat"] - S[i]["lat"])
    lon = S[i]["lon"] + f * (S[i + 1]["lon"] - S[i]["lon"])
    k = math.cos(math.radians(LAT0))
    heading = math.degrees(math.atan2((S[i + 1]["lon"] - S[i]["lon"]) * k, S[i + 1]["lat"] - S[i]["lat"])) % 360
    return lat, lon, heading


def chase_rows(rail, s_list, phases=None, stops=None):
    """Camera rows for a chase film: the camera LEAD metres behind the tourer along its heading, looking at it."""
    rows = []
    for n, s in enumerate(s_list):
        lat, lon, hd = at(rail, s)
        k = math.cos(math.radians(LAT0))
        clat = lat - LEAD * math.cos(math.radians(hd)) / M_PER_DEG
        clon = lon - LEAD * math.sin(math.radians(hd)) / (M_PER_DEG * k)
        rows.append({"t": n / FPS, "s": s, "lat": clat, "lon": clon, "altAglM": AGL, "pitchDeg": PITCH, "headingDeg": hd,
                     "phase": (phases or {}).get(n, "cruise"), "stop": (stops or {}).get(n, "")})
    return rows


class ViewCentre(unittest.TestCase):
    def test_a_steady_camera_gives_steady_steps(self):
        rail = straight_rail()
        s_list = [10 + MPS * n / FPS for n in range(int(300 / MPS * FPS))]
        sv = WE.view_centre_s(chase_rows(rail, s_list), rail)
        d = np.diff(sv)
        mean = d.mean()
        self.assertAlmostEqual(mean, MPS / FPS, delta=0.01)
        self.assertTrue((d > 0.5 * mean).all() and (d < 2 * mean).all(), (d.min(), d.max()))  # no zero runs, no 5 m step
        self.assertLess(max(abs(a - b) for a, b in zip(sv, s_list)), 0.05)

    def test_at_a_stop_where_the_tour_stands(self):
        rail = straight_rail()
        stand = 198.0  # the stop's dwell pano: the Rail's stop s (200) is the place itself, off the route
        s_list, phases, stops = [], {}, {}
        s = 150.0
        while s < stand:  # approach: arriving at walking pace
            phases[len(s_list)], stops[len(s_list)] = "approach", 0
            s_list.append(s)
            s = min(stand, s + MPS / FPS)
        for _ in range(90):  # dwell: 3 s at the stop
            phases[len(s_list)], stops[len(s_list)] = "dwell", 0
            s_list.append(stand)
        for n in range(1, 60):  # depart
            phases[len(s_list)], stops[len(s_list)] = "depart", 0
            s_list.append(stand + MPS * n / FPS)
        rows = chase_rows(rail, s_list, phases, stops)
        sv = WE.view_centre_s(rows, rail)
        dw = [v for v, r in zip(sv, rows) if r["phase"] == "dwell"]
        self.assertTrue(all(abs(v - stand) < 0.1 for v in dw))
        ap = [v for v, r in zip(sv, rows) if r["phase"] == "approach"]
        self.assertLessEqual(max(ap), stand + 1e-9)
        d = np.diff([v for v, r in zip(sv, rows) if r["phase"] == "approach"])
        self.assertLess(d.max(), 0.2)  # the last metres in come at walking pace, not in one jump
        self.assertTrue(all(b >= a for a, b in zip(sv, sv[1:])))

    def test_a_route_that_doubles_back_never_jumps_legs(self):
        rail = hairpin_rail()
        L = rail["samples"][-1]["s"]
        s_list = [5 + MPS * n / FPS for n in range(int((L - 10) / MPS * FPS))]
        sv = WE.view_centre_s(chase_rows(rail, s_list), rail)
        d = np.diff(sv)
        self.assertLess(d.max(), 0.5)
        self.assertGreaterEqual(d.min(), 0.0)
        self.assertLess(max(abs(a - b) for a, b in zip(sv, s_list)), 6.0)

    def test_a_film_that_runs_backward_is_not_forced_forward(self):
        rail = straight_rail()
        s_list = [100 - MPS * n / FPS for n in range(150)]
        sv = WE.view_centre_s(chase_rows(rail, s_list), rail)
        self.assertLess(sv[-1], sv[0] - 5)


if __name__ == "__main__":
    unittest.main()
