"""The review before a tour starts (engine/tourreview.py), sparse spacing (package.thin), and tourgen's options.
No network, no captures: python -m unittest tests.test_tourreview"""
import json
import os
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import package as P
from engine import tourgen as TG
from engine import tourreview as TR


def setUpModule():
    """These tests are about the rented flight, which only JE_DRONE_BACKEND=airgpu asks for (the film from 3D tiles is the default)."""
    p = mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "airgpu"})
    p.start()
    unittest.addModuleCleanup(p.stop)


class FixedLedger:
    """A pool ledger with fixed counts (svpools.Ledger's used/left/stops)."""

    def __init__(self, pool, month=0, today=0):
        from engine import svpools as SP
        self.stops, self._m, self._t = SP.STOPS[pool], month, today

    def used(self):
        return self._m, self._t

    def left(self):
        return max(0, self.stops["month"] - self._m), (None if self.stops["day"] is None else max(0, self.stops["day"] - self._t))


def pools(used=524, tiles=(0, 0), static=0):
    from engine import svpools as SP
    return SP.allowance(used, 4000, {"tiles": FixedLedger("tiles", *tiles), "static": FixedLedger("static", static)})


class Review(unittest.TestCase):
    def test_the_180_km_ride(self):
        # Request CAM3dk7SwWrCD1iH9htT: 180.67 km, 7 stops, Ride, with 524 loads used this month; tiles and static unused.
        r = TR.review(180670.0, 7, "ride", used=524, stop_at=4000, today="2026-11-18", pools=pools())
        self.assertTrue(r["rough"])
        a = r["allowance"]
        self.assertEqual({k: a[k] for k in ("used", "freeLeft", "stopAt", "resetsOn")},
                         {"used": 524, "freeLeft": 3476, "stopAt": 4000, "resetsOn": "2026-12-01"})
        self.assertEqual([a["pools"][p]["freePanos"] for p in ("dynamic", "tiles", "static")], [3476, 2812, 1500])
        self.assertEqual(a["freePanos"], 7788)
        full, sparse, _stops = r["streetview"]
        self.assertEqual((full["key"], full["spacingM"], full["panos"]), ("full", 10.0, 18075))
        self.assertFalse(full["withinFree"])
        self.assertEqual(full["beyondPools"], 18075 - 7788)
        self.assertEqual([(s["pool"], s["panos"]) for s in full["sources"]], [("dynamic", 3476), ("tiles", 2812), ("static", 1500)])
        self.assertEqual((sparse["key"], sparse["spacingM"]), ("sparse", 30.0))
        self.assertEqual(sparse["panos"], 6031)
        self.assertTrue(sparse["withinFree"])
        self.assertLessEqual(sparse["panos"], 0.9 * 7788)
        self.assertEqual([(s["pool"], s["panos"]) for s in sparse["sources"]], [("dynamic", 3476), ("tiles", 2555)])
        self.assertEqual(sparse["sources"][1]["days"], 7)  # 421 panos a day under the 13,500-request daily stop
        self.assertEqual(sparse["overUsd"], 0.0)
        self.assertEqual(r["clips"], {"count": 18074, "usd": 903.7, "onlyWith": ["full"]})
        # The drone flies the ride's clock, 10 m/s (1 m/s^2 in and out of 7 stops and the ends: 5 s lost each
        # time): 180.67 km is about 5.0 hours of flying, 5.1 with the stops (it was 16.8 at the walk's 3 m/s).
        self.assertAlmostEqual(r["drone"]["flightMin"], round((180670 / 10.0 + 16 * 5.0 + 7 * 25 + 12) / 60, 1))
        self.assertEqual((r["drone"]["cruiseMps"], r["drone"]["fps"]), (10.0, 60))
        self.assertIn("10 m/s", r["drone"]["note"])
        d = r["drone"]
        # planning on the PC (country: 5 s a km at 10 m/s); the recording as OBS records it today (the Kardamyli
        # ride: 339 MB a minute, one file uploaded after landing at 3.5 MB/s); the film's cut, packaging and upload
        # on the PC at the Kardamyli ride's measured rates; usd is the AirGPU machine's time
        self.assertAlmostEqual(d["planMin"], 15.1, delta=0.3)
        self.assertEqual(d["recordingProfile"], "today")
        self.assertEqual(d["uploadGb"], round(14220 / 42 * (d["flightMin"] + TR.RECORD_LEAD_MIN) / 1000, 1))
        self.assertEqual(d["uploadMin"], d["uploadMinWithoutSplitting"])
        self.assertAlmostEqual(d["uploadMin"], d["uploadGb"] * 1000 / 3.5 / 60, delta=0.5)
        self.assertAlmostEqual(d["cutMin"], d["flightMin"] * 3605 / 2518, delta=0.2)
        self.assertAlmostEqual(d["exportMin"], d["flightMin"] * 2286 / 2518, delta=0.2)
        self.assertAlmostEqual(d["filmGb"], d["flightMin"] * 1.5 / (2518 / 60), delta=0.02)
        self.assertAlmostEqual(d["usd"], round((d["flightMin"] + TR.DRONE_SETUP_MIN + d["uploadMin"]) / 60
                                               * TR.AIRGPU_USD_PER_HOUR, 2), places=2)
        parts = r["timeMin"]["droneParts"]
        self.assertEqual(set(parts), {"plan", "setup", "flight", "recordingUpload", "cut", "export", "packageUpload"})
        self.assertEqual(r["timeMin"]["droneExtra"], math.ceil(sum(parts.values())))
        self.assertIn("planning on the PC", d["note"])
        self.assertIn("to cut the film", d["note"])
        with mock.patch.object(TR, "RECORD_PROFILE", "crop"):  # OBS's crop recording, split: uploaded as it flies
            c = TR.drone_estimate(180670.0, 7, "ride")
        self.assertEqual(c["uploadGb"], round(TR.RECORD_MBPS * (c["flightMin"] + TR.RECORD_LEAD_MIN) * 60 / 8 / 1000, 1))
        self.assertLess(c["uploadMin"], 5.0)
        self.assertLess(c["usd"], d["usd"])
        ch = r["drone"]["cruiseChoices"]
        self.assertEqual([c["cruiseMps"] for c in ch], [10.0, 15.0, 20.0, 25.0])
        self.assertEqual([c["default"] for c in ch], [True, False, False, False])
        self.assertEqual(ch[0]["flightMin"], r["drone"]["flightMin"])
        self.assertEqual(ch[0]["usd"], r["drone"]["usd"])
        self.assertAlmostEqual(ch[2]["flightMin"], round((180670 / 20.0 + 16 * 2.5 + 7 * 25 + 12) / 60, 1))
        self.assertTrue(all(a["usd"] > b["usd"] for a, b in zip(ch, ch[1:])), "faster is cheaper")
        self.assertEqual(set(ch[0]), {"cruiseMps", "accelMps2", "flightMin", "planMin", "uploadMin", "usd", "default"})
        slow = TR.review(180670.0, 7, "ride", used=0, stop_at=4000, today="2026-11-30", pools=pools(), drone_cruise=3)
        self.assertGreater(slow["drone"]["flightMin"], 1000)  # droneCruiseMps 3: back to 16.8 hours
        self.assertIn("placeholder", r["drone"]["note"])
        self.assertGreater(r["timeMin"]["full"], r["timeMin"]["sparse"])

    def test_the_drone_rides_a_stops_spur_at_walking_pace(self):
        # A 10 km ride with two stops, one reached by a 1 km foot spur (out and back: 2 km of the route).
        base = TR.drone_estimate(10000.0, 2, "ride", 10.0)  # (at a given pace: the tour's own would keep 45 min)
        spur = TR.drone_estimate(10000.0, 2, "ride", 10.0, spur_m=2000.0, n_spurs=1)
        v, vs, a = base["cruiseMps"], 3.0, base["accelMps2"]
        extra_s = 2000.0 / vs - 2000.0 / v + 2 * (v - vs) ** 2 / (2 * a * v) - 2 * (v - vs) / (2 * a)
        self.assertAlmostEqual((spur["flightMin"] - base["flightMin"]) * 60, extra_s, delta=6)  # (minutes to 0.1)
        self.assertEqual(TR.spurs_of({"spurs": [{"s0": 100.0, "s1": 900.0}, {"s0": 2000.0, "s1": 2200.0}]}), (1000.0, 2))
        self.assertEqual(TR.spurs_of(stops=[{"spurM": 500.0}, {"spurM": 0.0}, {}]), (1000.0, 1))
        r = TR.review(10000.0, 2, "ride", used=0, stop_at=5000, pools=None, mapillary={"available": False},
                      spur_m=2000.0, n_spurs=1)
        self.assertEqual((r["drone"]["spurM"], r["drone"]["spurs"]), (2000.0, 1))
        own = TR.drone_estimate(10000.0, 2, "ride", None, spur_m=2000.0, n_spurs=1)  # the review's: the tour's own pace
        self.assertEqual(r["drone"]["flightMin"], own["flightMin"])
        self.assertEqual(next(c for c in r["drone"]["cruiseChoices"] if c["default"])["flightMin"], own["flightMin"])

    def test_the_tours_length_sets_the_pace(self):
        # The owner, 2026-11-22: a route that walks within 4 h (about 20 km) flies at walking pace, 3 m/s, at 60 fps,
        # however long the flight; a longer one flies at the pace that makes the flight about 45 min, at most
        # 10 m/s (the ride test's clean speed); Walk and Ride alike.
        self.assertTrue(TR.walkable(20000.0))
        self.assertFalse(TR.walkable(20001.0))
        for mode in ("walk", "ride"):
            for km, stops, mins in ((3, 3, 18.4), (15, 4, 85.6), (20, 4, 113.4)):
                self.assertEqual(TR.pace_for(km * 1000.0, stops, mode=mode), 3.0)
                d = TR.drone_estimate(km * 1000.0, stops, mode)
                self.assertAlmostEqual(d["flightMin"], mins, delta=0.15)
                self.assertEqual((d["cruiseMps"], d["fps"]), (3.0, 60))
            self.assertEqual(TR.pace_for(23852.6, 5, 821.7, 2, mode=mode), 10.0)  # Kardamyli: 46.4 min even at 10
            self.assertEqual(TR.pace_for(180000.0, 7, mode=mode), 10.0)
            self.assertAlmostEqual(TR.drone_estimate(180000.0, 7, mode)["flightMin"], 304.4, delta=0.2)
            v = TR.pace_for(21000.0, 0, mode=mode)  # just past walkable: between 3 and 10, the 45-min pace
            self.assertTrue(3.0 < v < 10.0, v)
            self.assertAlmostEqual(TR.drone_estimate(21000.0, 0, mode, v)["flightMin"], 45.0, delta=0.15)
            self.assertEqual(TR.drone_estimate(21000.0, 0, mode)["cruiseMps"], v)
        choices = TR.cruise_choices(21000.0, 0, "ride")
        self.assertEqual([c["cruiseMps"] for c in choices if c["default"]], [v])

    def test_the_speed_films_size(self):
        # Kardamyli (2026-11-22): its three speed films were 1.41 GB and took 37 min to make; the estimate a little over.
        d = TR.drone_estimate(23852.6, 5, "ride", None, 821.7, 2)
        self.assertTrue(1.41 <= d["speedFilmsGb"] <= 1.41 * 1.15, d["speedFilmsGb"])
        self.assertTrue(36.6 <= d["speedFilmsMin"] <= 36.6 * 1.2, d["speedFilmsMin"])
        # A walkable tour (3 m/s) gets four films (every speed but walking), the fastest x83
        self.assertGreater(TR.drone_estimate(3000.0, 3, "ride")["speedFilmsGb"], TR.drone_estimate(3000.0, 3, "ride")["filmGb"])

    def test_the_speeds_a_tour_offers(self):
        from engine.timeline import tour_speeds
        walkable = tour_speeds(3.0)  # every speed; walking is the base film at 0.46x
        self.assertEqual([s["key"] for s in walkable], ["walk", "slowDrive", "fastDrive", "slowPlane", "fastPlane"])
        self.assertEqual((walkable[0]["film"], walkable[0]["rate"]), ("base", 0.463))
        self.assertEqual(walkable[1]["film"], "slowDrive")
        self.assertAlmostEqual(walkable[4]["factor"], 83.33, places=2)
        ten = tour_speeds(10.0)  # Kardamyli: walking would play at 0.14x, under 0.4: not offered
        self.assertEqual([(s["key"], s["film"]) for s in ten],
                         [("slowDrive", "base"), ("fastDrive", "fastDrive"), ("slowPlane", "slowPlane"),
                          ("fastPlane", "fastPlane")])
        self.assertAlmostEqual(ten[0]["rate"], 0.8333, places=4)
        self.assertEqual([s["factor"] for s in ten[1:]], [2.7778, 6.9444, 25.0])

    def test_mount_vernon_walk(self):
        r = TR.review(1560.0, 4, "walk", used=524, stop_at=4000, today="2026-11-30", pools=pools())
        full, sparse, _stops = r["streetview"]
        self.assertEqual(full["panos"], 161)
        self.assertTrue(full["withinFree"])
        self.assertEqual(full["overUsd"], 0.0)
        self.assertEqual(full["sources"], [{"pool": "dynamic", "panos": 161}])
        self.assertEqual(sparse["spacingM"], 25.0)  # never under 25 m
        self.assertEqual(sparse["panos"], 68)
        self.assertEqual(r["clips"]["count"], 160)
        self.assertEqual(r["allowance"]["resetsOn"], "2026-12-01")
        self.assertAlmostEqual(r["drone"]["flightMin"], round((1560 / 3.0 + 10 * 2.5 + 4 * 25 + 12) / 60, 1))
        self.assertIn("3 m/s (walk)", r["drone"]["note"])
        # a city walk plans slowly (0.5 s a sample, a sample every 1.5 m): about 5.6 min a km
        self.assertAlmostEqual(r["drone"]["planMin"] / 1.56, 5.6, delta=0.3)
        self.assertEqual([(c["cruiseMps"], c["default"]) for c in r["drone"]["cruiseChoices"]], [(3.0, True)])
        self.assertEqual(set(r["timeMin"]), {"full", "sparse", "stops", "clipsExtra", "droneExtra", "droneParts"})

    def test_sparse_spacing_rules(self):
        self.assertEqual(TR.sparse_spacing(180670, 7, 3476), 60.0)
        self.assertEqual(TR.sparse_spacing(1000, 2, 3476), 25.0)        # never under 25 m
        self.assertEqual(TR.sparse_spacing(2_000_000, 7, 3476), 250.0)  # never over 250 m
        self.assertEqual(TR.sparse_spacing(5000, 0, 0), 250.0)          # nothing left: the widest, still not within
        for route in (12345.0, 55555.0, 99999.0):
            sp = TR.sparse_spacing(route, 3, 2000)
            self.assertEqual(sp % 5, 0)
            if 25 < sp < 250:
                self.assertLessEqual(TR.panos_at(route, sp, 3), 0.9 * 2000)

    def test_over_usd_counts_only_beyond_the_free_5000(self):
        self.assertEqual(TR.over_usd(4000, 900), 0.0)
        self.assertEqual(TR.over_usd(4000, 2000), 14.0)
        self.assertEqual(TR.over_usd(6000, 1000), 14.0)
        self.assertEqual(TR.next_month_first("2026-12-05"), "2027-01-01")

    def test_options_default_to_a_full_tour(self):
        self.assertEqual(TR.options_of({}), {"streetview": "full", "clips": True, "drone": True, "droneCruiseMps": None})
        self.assertEqual(TR.options_of({"options": {"streetview": "sparse", "clips": True, "drone": False}}),
                         {"streetview": "sparse", "clips": False, "drone": False, "droneCruiseMps": None})  # clips only with full
        self.assertEqual(TR.options_of({"options": {"droneCruiseMps": 12}})["droneCruiseMps"], 12.0)
        self.assertEqual(TR.options_of({"options": {"streetview": "weird"}})["streetview"], "full")


class Thin(unittest.TestCase):
    def test_keeps_the_spacing_the_stops_and_the_ends(self):
        cands = [{"panoId": f"p{i}", "firstS": float(i * 10)} for i in range(101)]  # 0..1000 m every 10 m
        cands[37]["dwell"] = True
        out = P.thin(cands, 60.0, {"p73"})
        ids = [c["panoId"] for c in out]
        self.assertEqual(ids[0], "p0")
        self.assertEqual(ids[-1], "p100")
        self.assertIn("p37", ids)
        self.assertIn("p73", ids)
        gaps = [b["firstS"] - a["firstS"] for a, b in zip(out, out[1:])]
        self.assertLessEqual(max(gaps), 60.0)
        self.assertLess(len(out), 30)


class Options(unittest.TestCase):
    """tourgen with the request's options: skipped stages, the sparse spacing, the estimate."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = [mock.patch.object(TG, "WORK", self.root / "tourgen"), mock.patch.object(TG, "DATA", self.root)]
        for p in self.p:
            p.start()
        pdir = self.root / "packages" / "a-to-b-streetview"
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text("{}")

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def tour(self, **job):
        from tests.test_tourgen import Fake
        f = self.root / "job.json"
        f.write_text(json.dumps({"id": "req1", "slug": "a-to-b", **job}))
        self.status = self.root / "status.jsonl"
        return Fake(f, TG.Status(self.status))

    def states(self):
        lines = [json.loads(x) for x in self.status.read_text(encoding="utf-8").splitlines()]
        return {x["key"]: x for x in lines if x["state"] != "running"}, lines

    def test_no_clips_no_drone_finishes_cleanly(self):
        t = self.tour(options={"streetview": "full", "clips": False, "drone": False})
        self.assertEqual(t.run(), 0)
        st, lines = self.states()
        self.assertEqual((st["clips"]["state"], st["drone"]["state"]), ("skipped", "skipped"))
        self.assertEqual(st["library"]["state"], "done")
        self.assertNotIn("needUsd", st["clips"])
        est = next(x for x in lines if x["key"] == "estimate")["estimate"]
        self.assertEqual((est["clips"], est["clipsUsd"], est["droneUsd"]), (0, 0.0, 0.0))
        self.assertFalse(any(c[0] == "clips" for c in t.calls if isinstance(c, tuple)))

    def test_a_sparse_tour_skips_clips_and_passes_its_spacing(self):
        review = TR.review(180670.0, 7, "ride", used=524, stop_at=4000, pools=pools())
        t = self.tour(options={"streetview": "sparse", "clips": True, "drone": True}, review=review,
                      approvals={"clipsUsd": 100, "droneUsd": 100})
        self.assertEqual(t.spacing(), 30.0)
        t.rail_slug = "a-to-b"
        self.assertEqual(TG.Tour.capture_cmd(t)[-3:], ["--pools", "--spacing", "30"])
        t.run()
        st, _ = self.states()
        self.assertEqual(st["clips"]["state"], "skipped")
        self.assertIn("sparse", st["clips"]["detail"])

    def test_sparse_without_a_review_works_it_out(self):
        t = self.tour(options={"streetview": "sparse"})
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 180670.0}], "stops": [{}] * 7}, "panos": []}
        self.assertEqual(t.spacing(), TR.sparse_spacing(180670.0, 7, 4000 - 100))  # Fake's loads: 100 of 4000

    def test_drone_approval_uses_the_reviews_figure(self):
        t = self.tour(options={"streetview": "full", "clips": False, "drone": True},
                      review={"drone": {"usd": 3.75}}, approvals={"droneUsd": 1.0})
        t.run()
        st, _ = self.states()
        self.assertEqual(st["drone"]["state"], "blocked")
        self.assertEqual(st["drone"]["needUsd"], 3.75)

    def test_a_drone_led_tour_skips_clips_captures_the_stops_and_needs_its_drone(self):
        t = self.tour(options={"streetview": "stops", "clips": True, "drone": True}, mode="ride",
                      approvals={"clipsUsd": 100, "droneUsd": 100})
        self.assertTrue(t.drone_led())
        self.assertIsNone(t.spacing())
        t.rail_slug = "a-to-b"
        self.assertEqual(TG.Tour.capture_cmd(t)[-2:], ["--pools", "--stops"])
        t.run()
        st, lines = self.states()
        self.assertEqual(st["clips"]["state"], "skipped")
        self.assertEqual(st["clips"]["detail"], "a drone-led tour has no clips")
        self.assertNotEqual(st["drone"]["state"], "skipped")
        est = next(x for x in lines if x["key"] == "estimate")["estimate"]
        self.assertEqual((est["clips"], est["clipsUsd"]), (0, 0.0))
        self.assertTrue(any("drone-led" in n for n in est["notes"]))

    def test_a_drone_led_tour_run_without_its_drone_fails(self):
        from tests.test_tourgen import Fake
        f = self.root / "job.json"
        f.write_text(json.dumps({"id": "req1", "slug": "a-to-b", "options": {"streetview": "stops"}}))
        self.status = self.root / "status.jsonl"
        t = Fake(f, TG.Status(self.status), no_drone=True)
        with self.assertRaises(RuntimeError):
            t.stage_drone({})

    def test_a_drone_led_tour_waits_for_its_film_before_package_upload_and_library(self):
        from tests.test_tourgen import Fake
        job = {"options": {"streetview": "stops", "drone": True}, "mode": "ride", "approvals": {"droneUsd": 100}}
        t = self.tour(**job)
        self.assertEqual(t.run(), 0)
        st, lines = self.states()
        for k in ("package", "upload", "library"):
            self.assertEqual((st[k]["state"], st[k]["detail"]), ("pending", "waiting for the drone film"), k)
        self.assertEqual(st["drone"]["state"], "blocked")  # chase path written, queued for the manager
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "export" for c in t.calls), "nothing packaged")
        self.assertFalse(any(x["key"] == "result" for x in lines), "no result: no filmless tour in the library")
        # The film arrives; the runner sends a Go: package, upload and library run, every earlier stage kept.
        t2 = Fake(self.root / "job.json", TG.Status(self.status))
        t2.drone = {"film": "msfs-chase-v2.mp4", "csv": "camera-msfs-chase-v2.csv", "hfovDeg": 72.04}
        self.assertEqual(t2.run(), 0)
        st, lines = self.states()
        self.assertEqual([st[k]["state"] for k in ("drone", "package", "upload", "library")], ["done"] * 4)
        self.assertNotIn("capture", t2.calls, "the panoramas are not captured again")
        self.assertIn(("export", False, True), t2.calls)
        self.assertTrue(any(x["key"] == "result" for x in lines))

    def test_a_tour_the_runner_marked_drone_required_waits_too(self):
        t = self.tour(options={"streetview": "full", "clips": False, "drone": True}, droneRequired=True,
                      approvals={"droneUsd": 100})
        self.assertTrue(t.drone_required())
        t.run()
        st, _ = self.states()
        self.assertEqual(st["library"]["detail"], "waiting for the drone film")
        t3 = self.tour(options={"streetview": "full", "clips": False, "drone": True})
        self.assertFalse(t3.drone_required())

    def test_a_baltimore_sized_cesium_film_is_no_longer_refused_and_airgpu_figures_are_unchanged(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "cesium"}):
            review = TR.review(55585.7, 21, "ride", used=0, stop_at=4000, pools=pools())
        t = self.tour(options={"streetview": "stops", "drone": True}, mode="ride", review=review, approvals={"droneUsd": 100})
        self.assertGreaterEqual(t.upload_limit_gb(), 16.9)   # Baltimore's package: 16.9 GB of film, speed films and inset
        with mock.patch.dict(os.environ, {"JE_DRONE_BACKEND": "airgpu"}):
            old = TR.drone_estimate(55585.7, 21, "ride", cruise=10.0, backend="airgpu")
        self.assertAlmostEqual(old["filmGb"], round(old["flightMin"] * TR.FILM_MB_PER_MIN * old["fps"] / 60.0 / 1000.0, 2), places=2)

    def test_the_upload_limit_follows_the_reviews_film_and_the_note_its_figure(self):
        review = TR.review(180670.0, 7, "ride", used=524, stop_at=4000, pools=pools())
        t = self.tour(options={"streetview": "stops", "drone": True}, mode="ride", review=review,
                      approvals={"droneUsd": 100})
        t.rail_path = None  # the review's route (the tour's own Rail: its pace is the review's)
        t.pkg = lambda: {"rail": {"samples": [{"s": 0.0}, {"s": 180670.0}], "stops": [{}] * 7}}
        film = review["drone"]["filmGb"]
        self.assertGreater(film, 2.0)  # a 305-minute film's segments, and its speed films beside it
        self.assertAlmostEqual(t.upload_limit_gb(), round((film + review["drone"]["speedFilmsGb"] + TR.PACKAGE_REST_GB) * 1.2, 2))
        self.assertEqual(TG.Tour.upload_cmd(t, "a-to-b")[-2:], ["--limit-gb", f"{t.upload_limit_gb():g}"])
        t.run(estimate_only=True)
        _, lines = self.states()
        est = next(x for x in lines if x["key"] == "estimate")["estimate"]
        drone_notes = [n for n in est["notes"] if n.startswith("drone")]
        self.assertEqual(len(drone_notes), 1)
        self.assertIn(f"${review['drone']['usd']:.2f}", drone_notes[0])
        self.assertNotIn("flat", drone_notes[0])
        self.assertEqual(self.tour().upload_limit_gb(), 2.0, "no review: the plain 2 GB")

    def test_a_go_without_options_is_a_full_tour(self):
        t = self.tour()
        self.assertIsNone(t.spacing())
        self.assertEqual(TG.Tour.capture_cmd(t)[-2:], ["streetview", "--pools"])
        t.run()
        st, _ = self.states()
        self.assertEqual(st["clips"]["state"], "blocked")  # waits for approval, as before


if __name__ == "__main__":
    unittest.main()
