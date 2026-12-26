"""The drone-led tour format (options.streetview "stops", 2026-11-18): Street View at the stops, Mapillary between,
the drone film carrying the ride. engine/package.py stops_select, mapillary_spaced, mapillary_fill;
engine/tourreview.py's "stops" choice; engine/webexport.py layout, providers and far steps. All with fakes: no
capture, no Mapillary call.

    python -m unittest tests.test_drone_led
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import package as PK
from engine import tourreview as TR


def cand(pid, s, **kw):
    return {"panoId": pid, "firstS": float(s), **kw}


class StopsSelect(unittest.TestCase):
    rail = {"stops": [{"id": "a", "s": 200.0}, {"id": "b", "s": 1000.0}]}

    def test_the_panos_at_the_stops_and_the_ends(self):
        cs = [cand(f"p{s}", s) for s in range(0, 1301, 10)]  # a pano every 10 m
        got = [c["firstS"] for c in PK.stops_select(cs, self.rail, keep=set())]
        self.assertEqual(got, [0.0, 180.0, 190.0, 200.0, 210.0, 220.0, 980.0, 990.0, 1000.0, 1010.0, 1020.0, 1300.0])

    def test_a_dwell_pick_beyond_the_span_is_kept(self):
        cs = [cand("start", 0), cand("dw", 260), cand("mid", 600), cand("end", 1300)]
        got = [c["panoId"] for c in PK.stops_select(cs, self.rail, keep={"dw"})]
        self.assertEqual(got, ["start", "dw", "end"])


    def test_the_panos_along_a_foot_spur_are_kept_and_probed(self):
        # Stop b stands at the end of a spur run out and back over s 900-1100 (engine/stopreach.py).
        rail = {**self.rail, "spurs": [{"s0": 900.0, "s1": 1100.0, "stopId": "b", "mode": "foot"}]}
        cs = [cand(f"p{s}", s) for s in range(0, 1301, 10)]
        got = [c["firstS"] for c in PK.stops_select(cs, rail, keep=set())]
        self.assertEqual(got, [0.0, 180.0, 190.0, 200.0, 210.0, 220.0] + [float(x) for x in range(900, 1101, 10)] + [1300.0])
        w = PK.stops_windows({**rail, "samples": [{"s": 0.0}, {"s": 1300.0}]})
        self.assertIn((900.0 - PK.SV_STEP_M, 1100.0 + PK.SV_STEP_M), w)


class StopsProbesOnlyNearStops(unittest.TestCase):
    """A drone-led tour's dry run and selection probe Street View metadata only near its stops and ends (a generated
    Rail has no index: the whole route was walked every 10 m, 175 probes a minute, request syb9kDzPXQauKVEDbMgg)."""

    def rail(self):
        from engine.geo import to_lonlat, to_metric
        x0, y0 = to_metric(-76.6155, 39.2976)
        S = []
        for k in range(0, 3001, 5):  # 3 km due north in 5 m samples
            lon, lat = to_lonlat(x0, y0 + k)
            S.append({"s": float(k), "lat": lat, "lon": lon, "heading": 0.0})
        return {"slug": "t", "samples": S, "stops": [{"id": "a", "s": 1000.0}, {"id": "b", "s": 2200.0}]}

    def test_only_the_stops_and_ends_are_probed(self):
        rail = self.rail()
        lat_s = [(p["lat"], p["s"]) for p in rail["samples"]]
        probed = []

        def meta(key, lat, lon, radius, source, fresh=False):
            s_ = min(lat_s, key=lambda t: abs(t[0] - lat))[1]
            probed.append(s_)
            return {"status": "OK", "pano_id": f"p{int(s_)}", "copyright": "© Google", "date": "2024-05",
                    "location": {"lat": lat, "lng": lon}}
        keep = lambda out, *a, **k: (out, [], 0)  # noqa: E731
        with mock.patch.object(PK, "env", return_value="k"), mock.patch.object(PK, "_sv_meta", meta),                 mock.patch.object(PK, "_refresh_retired", keep), mock.patch.object(PK, "_prefer_newer", keep),                 mock.patch.object(PK, "_keep_captured", lambda out, *a, **k: (out, [])),                 mock.patch.object(PK, "_dedupe_cands", lambda out, *a, **k: (out, [])):
            cands, probes, _ = PK._streetview_candidates(rail, windows=PK.stops_windows(rail))
            self.assertTrue(probed)
            far = [x for x in probed if min(abs(x - y) for y in (0.0, 1000.0, 2200.0, 3000.0)) > 60.0]
            self.assertEqual(far, [], "no probe more than 60 m from a stop or an end")
            self.assertLessEqual(len(probed), 2 * 8 + 2 * 2)  # 70 m around each stop, 10 m at each end, every 10 m
            got = PK.stops_select(cands, rail, keep=set())
            self.assertEqual(got[0]["firstS"], 0.0)
            self.assertEqual(got[-1]["firstS"], 3000.0)
            n_all = len(probed)
            probed.clear()
            PK._streetview_candidates(rail)  # a full tour: the whole route
            self.assertGreater(len(probed), 10 * n_all)

    def test_the_package_build_passes_the_windows_only_for_a_stops_tour(self):
        rail = self.rail()
        seen = []

        def cands(r, newer=False, windows=None):
            seen.append(windows)
            return [], 0, []
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "rails").mkdir()
            (root / "rails" / "t.json").write_text(json.dumps(rail), encoding="utf-8")
            with mock.patch.object(PK, "ROOT", root), mock.patch.object(PK, "PACKAGES", root / "packages"),                     mock.patch.object(PK, "_streetview_candidates", cands), mock.patch.object(PK, "env", return_value="k"),                     mock.patch.object(PK, "stops_reach", lambda c, *a, **k: (c, 0, 0)),                     mock.patch.object(PK, "_dwell_panos", lambda *a, **k: {}):
                PK.build_streetview("t", dry_run=True, stops_only=True)
                PK.build_streetview("t", dry_run=True)
        self.assertEqual(seen[0], PK.stops_windows(rail))
        self.assertIsNone(seen[1])


class StopsReach(unittest.TestCase):
    """A stop with no Street View in its span looks along the road within 150 m for the official panorama nearest it
    (the Kardamyli ride: 3 of 5 stops had none; a single large-radius call answers a contributor's photosphere)."""

    def rail(self):
        S = [{"s": float(k), "lat": 39.0 + k * 1e-5, "lon": -76.0} for k in range(0, 3001, 5)]
        return {"samples": S, "stops": [{"id": "a", "s": 500.0}, {"id": "b", "s": 1500.0}, {"id": "c", "s": 2500.0}]}

    def test_the_nearest_official_pano_along_the_road(self):
        rail = self.rail()
        lat_s = {round(p["lat"], 7): p["s"] for p in rail["samples"]}
        asked = []

        def meta(key, lat, lon, radius, source):
            s_ = lat_s[round(lat, 7)]
            asked.append(s_)
            if 1580 <= s_ <= 1600:  # an official pano 80-100 m on from stop b
                return {"status": "OK", "pano_id": f"g{int(s_)}", "copyright": "© 2026 Google", "location": {"lat": lat, "lng": lon}}
            if 1450 <= s_ <= 1470:  # a contributor's photosphere nearer to b: not taken
                return {"status": "OK", "pano_id": "c1", "copyright": "© Someone", "location": {"lat": lat, "lng": lon}}
            return {"status": "ZERO_RESULTS"}
        have = [{"panoId": "x", "firstS": 2510.0}]  # stop c is covered already
        with mock.patch("engine.package._rail_line"), mock.patch("engine.package.rail_s"):
            out, probes, added = PK.stops_reach(have, rail, "k", meta=meta)
        self.assertEqual(added, 1)
        got = next(c for c in out if c.get("dwell"))
        self.assertEqual((got["panoId"], got["firstS"], got["reachM"]), ("g1580", 1580.0, 80.0))
        self.assertTrue(all(abs(x - 500) <= 150 or abs(x - 1500) <= 150 for x in asked), "only around a and b")
        self.assertLessEqual(probes, 2 * 31)
        self.assertNotIn("c1", [c["panoId"] for c in out])


class PackageFiles(unittest.TestCase):
    def test_the_progressive_film_stays_out_of_a_segmented_package(self):
        from engine import webupload as WU
        from engine.webexport import drone_aside
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "web" / "t"
            (src / "drone" / "seg").mkdir(parents=True)
            for f in ("drone/drone.mp4", "drone/drone.src", "drone/seg/init.mp4", "drone/track.json", "panos/000.jpg"):
                (src / f).parent.mkdir(parents=True, exist_ok=True)
                (src / f).write_bytes(b"x")
            (src / "manifest.json").write_text(json.dumps({"drone": {"segments": {"init": "drone/seg/init.mp4"}}}))
            names = [p.relative_to(src).as_posix() for p in WU.package_files(src)]
            self.assertEqual(names, ["drone/seg/init.mp4", "drone/track.json", "manifest.json", "panos/000.jpg"])
            (src / "manifest.json").write_text(json.dumps({"drone": {"video": "drone/drone.mp4"}}))  # an old manifest
            self.assertIn("drone/drone.mp4", [p.relative_to(src).as_posix() for p in WU.package_files(src)])
            self.assertEqual(drone_aside(Path(d), "t")[0], Path(d) / "web-aside" / "t-drone.mp4")



class MapillarySpacing(unittest.TestCase):
    def test_one_every_150_m_between_the_stops_never_inside_a_stop_span_or_at_the_ends(self):
        cs = [{"id": str(i), "s": float(s), "offsetM": 3.0} for i, s in
              enumerate([5, 30, 100, 150, 190, 215, 260, 300, 455, 460, 900, 1290])]
        got = [c["s"] for c in PK.mapillary_spaced(cs, [200.0], (0.0, 1300.0))]
        # 5 (the start's span), 190 and 215 (the stop's), 1290 (the end's) are out; then one every 150 m from 30
        self.assertEqual(got, [30.0, 260.0, 455.0, 900.0])
        self.assertTrue(all(b - a >= 150 for a, b in zip(got, got[1:])))

    def test_the_nearest_of_two_at_the_same_place_is_first(self):
        cs = [{"id": "far", "s": 400.0, "offsetM": 12.0}, {"id": "near", "s": 400.0, "offsetM": 2.0}]
        self.assertEqual([c["id"] for c in PK.mapillary_spaced(cs, [], (0.0, 1000.0))], ["near"])


class MapillaryFill(unittest.TestCase):
    rail = {"samples": [{"s": 0.0}, {"s": 1300.0}], "stops": [{"s": 600.0}]}

    def test_no_token_builds_without_mapillary_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            def no_token():
                raise LookupError("MAPILLARY_CLIENT_TOKEN is not set in .env")
            panos, info = PK.mapillary_fill(self.rail, Path(tmp), log=lambda *_: None, token_fn=no_token,
                                            candidates_fn=lambda *a: self.fail("no call without a token"))
            self.assertEqual(panos, [])
            self.assertFalse(info["available"])
            self.assertIn("no MAPILLARY_CLIENT_TOKEN", info["note"])

    def test_picked_panoramas_carry_provider_date_creator_and_licence(self):
        cands = [{"id": "111", "lat": 39.3, "lon": -76.6, "s": 100.0, "offsetM": 4.0, "capturedAt": 1, "credit": None},
                 {"id": "222", "lat": 39.3, "lon": -76.6, "s": 180.0, "offsetM": 2.0, "capturedAt": 2, "credit": None},
                 {"id": "333", "lat": 39.3, "lon": -76.6, "s": 900.0, "offsetM": 9.0, "capturedAt": 3, "credit": None}]
        details = {"111": {"url": "https://x/111.jpg", "captured_at": 1690000000000, "creator": {"username": "ann"},
                           "computed_compass_angle": 87.5, "width": 2048, "height": 1024},
                   "333": {"url": "https://x/333.jpg", "captured_at": 1700000000000, "creator": {"username": "bo"},
                           "compass_angle": 10.0, "width": 2048, "height": 1024}}
        got_ids = []
        with tempfile.TemporaryDirectory() as tmp:
            def dl(url, dst):
                dst.write_bytes(b"jpg")
            panos, info = PK.mapillary_fill(self.rail, Path(tmp), log=lambda *_: None, token_fn=lambda: "t",
                                            candidates_fn=lambda rail, token: cands,
                                            details_fn=lambda ids: got_ids.extend(ids) or details, download_fn=dl)
            self.assertEqual(got_ids, ["111", "333"])  # 222 is 80 m after 111: thinned
            self.assertEqual([p["id"] for p in panos], ["mly-111", "mly-333"])
            p = panos[0]
            self.assertEqual((p["provider"], p["license"], p["credit"], p["capturedAt"], p["centerHeading"]),
                             ("mapillary", "CC BY-SA 4.0", "ann", 1690000000000, 87.5))
            self.assertEqual(p["file"], "panos/mly-111.jpg")
            self.assertTrue((Path(tmp) / "panos" / "mly-333.jpg").exists())
            self.assertTrue(info["available"])
            self.assertEqual((info["panos"], info["candidates"]), (2, 3))

    def test_mapillary_unreachable_is_not_a_failed_tour(self):
        with tempfile.TemporaryDirectory() as tmp:
            def down(rail, token):
                raise ConnectionError("no route")
            panos, info = PK.mapillary_fill(self.rail, Path(tmp), log=lambda *_: None, token_fn=lambda: "t",
                                            candidates_fn=down)
            self.assertEqual(panos, [])
            self.assertFalse(info["available"])
            self.assertIn("did not answer", info["note"])


class MapillaryCount(unittest.TestCase):
    def rail(self, crs=None):
        from engine.geo import to_lonlat, to_metric
        x0, y0 = to_metric(-76.6155, 39.2976)
        samples = []
        for k in range(0, 1301, 10):
            lon, lat = to_lonlat(x0, y0 + k)
            samples.append({"s": float(k), "lat": lat, "lon": lon, "heading": 0.0})
        r = {"slug": "t", "samples": samples, "stops": [{"s": 600.0}]}
        if crs:
            r["metricCrs"] = crs
        return r

    def test_it_counts_and_says_what_a_drone_led_tour_would_take(self):
        cands = [{"id": str(i), "s": float(s), "offsetM": 2.0, "capturedAt": 1690000000000 if i % 2 else 1600000000000}
                 for i, s in enumerate([50, 120, 300, 590, 610, 900, 1250])]
        r = PK.mapillary_count(self.rail(), token_fn=lambda: "t", candidates_fn=lambda rail, token: cands)
        self.assertEqual((r["spherical360Within15m"], r["droneLedPicks"], r["requests"]), (7, 4, 0))
        self.assertEqual(r["byYear"], {2020: 4, 2023: 3})
        self.assertGreater(r["boxes"], 0)
        self.assertEqual(r["lengthKm"], 1.3)

    def test_a_route_in_another_zone_needs_its_crs(self):
        with self.assertRaises(SystemExit):
            PK.mapillary_count(self.rail("EPSG:32634"), token_fn=lambda: "t", candidates_fn=lambda *a: [])


class RouteClock(unittest.TestCase):
    """A drone-led tour's film clock comes from the route, not from hopping the gaps between its few panoramas
    (request syb9kDzPXQauKVEDbMgg: 23.8 km crossed as "gap" in 37 s, the estimate 43 min)."""

    def rail(self, length=5000.0, stops=(1500.0, 3800.0)):
        from engine.geo import to_lonlat, to_metric
        x0, y0 = to_metric(-76.6155, 39.2976)
        S = []
        for k in range(0, int(length) + 1, 5):
            lon, lat = to_lonlat(x0, y0 + k)
            S.append({"s": float(k), "lat": lat, "lon": lon, "heading": 0.0, "forward": 0.0, "groundM": 10.0,
                      "groundEllM": -23.0})
        st = []
        for i, x in enumerate(stops):
            lon, lat = to_lonlat(x0 + 30, y0 + x)
            st.append({"id": f"s{i}", "s": x, "lat": lat, "lon": lon, "title": f"Stop {i}"})
        return {"slug": "led", "title": "Led", "samples": S, "stops": st, "heightDatum": {"geoidOffsetM": -33.0}}

    def stop_panos(self, rail):
        out = [0.0, rail["samples"][-1]["s"]]
        for st in rail["stops"]:
            out += [st["s"] + d for d in (-20, -10, 0, 10, 20)]
        return sorted(out)

    def export(self, layout):
        """msfs.export on a package of the stops' panoramas only, in a temporary data folder."""
        from engine import msfs, timeline as TL
        rail = self.rail()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pdir = root / "packages" / "led-streetview"
        pdir.mkdir(parents=True)
        panos = [{"id": f"p{int(x)}", "s": x, "lat": rail["samples"][int(x // 5)]["lat"],
                  "lon": rail["samples"][int(x // 5)]["lon"], "file": "none.jpg"} for x in self.stop_panos(rail)]
        (pdir / "package.json").write_text(json.dumps({"rail": rail, "panos": panos, **({"layout": layout} if layout else {})}),
                                           encoding="utf-8")
        ck = TL.drone_clock("ride")
        with mock.patch("engine.package.PACKAGES", root / "packages"), mock.patch("engine.publish.JOURNEYS", root / "journeys"),                 mock.patch("engine.studio.synthetic_export", lambda rail: {}):
            msfs.export("led-streetview", cruise=ck["cruiseMps"], accel=ck["accelMps2"], fps=ck["fps"], audio=False)
        return json.loads((root / "journeys" / "led" / "camera-msfs.json").read_text(encoding="utf-8")), ck

    def test_a_drone_led_package_cruises_its_whole_route(self):
        from collections import Counter
        from engine import timeline as TL
        doc, ck = self.export("drone-led")
        rows = doc["samples"]
        phases = Counter(r["phase"] for r in rows)
        self.assertNotIn("gap", phases)
        mid = [r for r in rows if 2200 < r["s"] < 3000]
        self.assertTrue(mid and all(r["phase"] == "cruise" and abs(r["speedMps"] - 10.0) < 1e-6 for r in mid))
        self.assertLessEqual(max(r["speedMps"] for r in rows), 10.0 + 1e-6)
        est = TR.drone_estimate(5000.0, 2, "ride", ck["cruiseMps"])["flightMin"] * 60
        # the estimate counts 25 s a stop; this export has no narration, so its dwells are timeline.DWELL_S (8 s)
        dur = rows[-1]["t"] + 2 * (TR.STOP_HOLD_S - TL.DWELL_S)
        self.assertLess(abs(dur - est) / est, 0.05, (dur, est))
        self.assertEqual(doc["camera"]["timeline"], {"rule": "route", "version": TL.TIMELINE_RULE_VERSION,
                                                     "gapMaxFactor": TL.GAP_MAX_FACTOR})

    def test_a_stop_stands_at_its_own_s_and_a_spur_is_ridden_at_walking_pace(self):
        """The route reaches each stop (engine/stopreach.py): the dwell is at the stop's s (a spur's end), not at a
        panorama elsewhere; the spur out and back is ridden at timeline.SPUR_MPS, the rest at the ride's cruise."""
        from engine import timeline as TL
        rail = self.rail()
        # Stop 0's dwell pick is a panorama 400 m on (the Kardamyli case); stop 1 is at the end of a spur that runs
        # out and back over s 3700-3900 (its turn at 3800).
        rail["stops"][0]["dwellPano"] = {"panoId": "p1900", "heading": 10.0, "lineOfSight": True}
        rail["spurs"] = [{"s0": 3700.0, "s1": 3900.0, "stopId": "s1", "mode": "foot"}]
        pano_s = self.stop_panos(rail) + [1900.0]
        ids = [f"p{int(x)}" for x in sorted(pano_s)]
        ck = TL.drone_clock("ride")
        tl = TL.build(rail, sorted(pano_s), fps=10, cruise=ck["cruiseMps"], accel=ck["accelMps2"], pano_ids=ids,
                      route_clock=True)
        dw = {}
        for f in tl.frames:
            if f.phase == "dwell":
                dw.setdefault(f.stop, set()).add(round(f.s, 1))
        self.assertEqual(dw, {0: {1500.0}, 1: {3800.0}})
        on = [f.v for f in tl.frames if 3700.5 <= f.s <= 3899.5]
        self.assertTrue(on and max(on) <= TL.SPUR_MPS + 1e-6, max(on))
        before = [f.v for f in tl.frames if 3000 < f.s < 3500]
        self.assertAlmostEqual(max(before), ck["cruiseMps"])
        after = [f.v for f in tl.frames if 4300 < f.s < 4700]
        self.assertAlmostEqual(max(after), ck["cruiseMps"], msg="back to cruise after the spur")
        # The panoramas' clock never borrows a distant pick either: stop 0 is held in its own panorama at 1500.
        st = TL.build(rail, sorted(pano_s), fps=10, cruise=3.0, pano_ids=ids)
        self.assertEqual({round(f.s, 1) for f in st.frames if f.phase == "dwell" and f.stop == 0}, {1500.0})

    def test_the_same_package_as_a_street_tour_hops_its_gaps_no_faster_than_the_cap(self):
        from engine import timeline as TL
        doc, ck = self.export(None)
        rows = doc["samples"]
        gap = [r for r in rows if r["phase"] == "gap"]
        self.assertTrue(gap, "a street tour still crosses its pano gaps fast")
        self.assertLessEqual(max(r["speedMps"] for r in gap), ck["cruiseMps"] * TL.GAP_MAX_FACTOR + 1e-6)
        self.assertEqual(doc["camera"]["timeline"]["rule"], "panoramas")

    def test_the_bridge_refuses_a_path_far_from_the_estimate(self):
        from engine import msfs
        msfs.check_duration(43 * 60, 43.0)
        msfs.check_duration(22 * 60, 43.0)
        with self.assertRaises(SystemExit) as e:
            msfs.check_duration(137.25, 43.4)
        self.assertIn("2.3 min", str(e.exception))
        self.assertIn("43.4 min", str(e.exception))
        with self.assertRaises(SystemExit):
            msfs.check_duration(90 * 60, 43.0)
        msfs.check_duration(1.0, None)  # no estimate: no check

    def test_cantons_street_export_is_unchanged(self):
        """The Canton walk's clock, built again by today's timeline, is the one its accepted film was flown on."""
        from engine import timeline as TL
        from engine.package import PACKAGES, SHARED
        name = "100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm"
        pf = PACKAGES / f"{name}-streetview" / "package.json"
        jf = SHARED / "data" / "journeys" / name / "camera-msfs.json"
        if not (pf.exists() and jf.exists()):
            self.skipTest("Canton's package is not on this machine")
        pkg = json.loads(pf.read_text(encoding="utf-8"))
        doc = json.loads(jf.read_text(encoding="utf-8"))
        narr = {d["stop"]: float(d["narration"]["seconds"]) for d in doc["dwells"] if d.get("narration", {}).get("seconds")}
        panos = sorted(pkg["panos"], key=lambda p: p["s"])
        tl = TL.build(pkg["rail"], [p["s"] for p in panos], fps=doc["clock"]["fps"], cruise=doc["camera"]["cruiseMps"],
                      dwell=doc["camera"]["dwellMinS"], pano_ids=[p["id"] for p in panos], narration_s=narr)
        self.assertEqual(len(tl.frames), len(doc["samples"]))
        for f, r in zip(tl.frames, doc["samples"]):
            self.assertAlmostEqual(f.s, r["s"], places=1)
            self.assertAlmostEqual(f.t, r["t"], places=2)
            self.assertEqual(f.phase, r["phase"])


def pools():
    return {"dynamic": {"freePanos": 3476, "used": 524, "stop": 4000},
            "tiles": {"freePanos": 2812, "dayStop": 13500}, "static": {"freePanos": 1500}}


class Review(unittest.TestCase):
    def test_the_180_km_ride_with_7_stops(self):
        with mock.patch("engine.svpools.plan", side_effect=lambda n, p: ([{"pool": "dynamic", "panos": n}], 0)):
            r = TR.review(180670.0, 7, "ride", used=524, stop_at=4000, today="2026-11-18", pools=pools(),
                          mapillary={"available": True, "note": "n"})
        stops = r["streetview"][2]
        self.assertEqual(set(stops), {"key", "spacingM", "panos", "newLoads", "withinFree", "overUsd", "sources",
                                      "beyondPools", "requiresDrone", "mapillary"})
        self.assertEqual((stops["key"], stops["spacingM"], stops["panos"], stops["newLoads"]), ("stops", None, 37, 37))
        self.assertTrue(stops["requiresDrone"])
        self.assertEqual(stops["mapillary"], {"available": True, "note": "n"})
        self.assertTrue(stops["withinFree"])
        self.assertIn("stops", r["timeMin"])
        self.assertEqual([o["key"] for o in r["streetview"]], ["full", "sparse", "stops"])

    def test_the_mapillary_status_reads_the_token_without_calling(self):
        with mock.patch("engine.imagery.env", return_value="secret"):
            self.assertTrue(TR.mapillary_status()["available"])
        with mock.patch("engine.imagery.env", side_effect=LookupError("unset")):
            st = TR.mapillary_status()
        self.assertFalse(st["available"])
        self.assertIn("without panoramas between the stops", st["note"])

    def test_a_stops_tour_has_no_clips_and_needs_its_drone(self):
        o = TR.options_of({"options": {"streetview": "stops", "clips": True, "drone": False}})
        self.assertEqual((o["streetview"], o["clips"], o["drone"]), ("stops", False, True))


class Manifest(unittest.TestCase):
    def export(self, layout, gaps, clips=False, mutate=None):
        from engine import webexport as WE
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name)
        s, panos = 0.0, []
        for i, g in enumerate([0.0, *gaps]):
            s += g
            prov = "mapillary" if i == 1 else "streetview"
            panos.append({"id": f"p{i}", "file": f"panos/p{i}.jpg", "lat": 39.3 + s * 1e-5, "lon": -76.6, "s": s,
                          "capturedAt": "2024-05", "provider": prov, "credit": "ann" if prov == "mapillary" else None,
                          "license": "CC BY-SA 4.0" if prov == "mapillary" else None, "width": 4096})
        samples = [{"s": x, "lat": 39.3 + x * 1e-5, "lon": -76.6, "heading": 0.0} for x in range(0, int(s) + 6, 5)]
        pkg = {"rail": {"slug": "t", "title": "T", "samples": samples, "stops": []}, "panos": panos}
        if layout:
            pkg["layout"] = layout
        if mutate:
            mutate(pkg)
        (data / "packages" / "t-streetview").mkdir(parents=True)
        (data / "packages" / "t-streetview" / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
        gate19 = None
        if clips:  # a clip made for every step (gate 19's layout: steps.json, request.json, the matched frames)
            gate19 = data / "clips"
            steps = []
            for i, (a, b) in enumerate(zip(panos, panos[1:])):
                key = f"{i:03d}_{a['s']:.1f}-{b['s']:.1f}"
                steps.append({"step": i, "key": key, "s": [a["s"], b["s"]], "gapM": round(b["s"] - a["s"], 2), "flags": []})
                d = gate19 / "steps" / key
                (d / "out-matched").mkdir(parents=True)
                (d / "request.json").write_text(json.dumps({"panos": [a["id"], b["id"]]}), encoding="utf-8")
                (d / "out-matched" / f"{WE.CLIP_N - 1:03d}.png").write_bytes(b"")
            (gate19 / "steps.json").write_text(json.dumps({"package": "t-streetview", "steps": steps}), encoding="utf-8")
        out = WE.export("t-streetview", data, gate19, {"manifest"}, drone=False, narration_wavs=[])
        return json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    def test_a_drone_led_tour(self):
        m = self.export("drone-led", [30.0, 90.0, 61.0, 60.0])
        self.assertEqual(m["layout"], "drone-led")
        self.assertEqual([p["provider"] for p in m["panos"]], ["streetview", "mapillary", "streetview", "streetview", "streetview"])
        self.assertEqual((m["panos"][1]["credit"], m["panos"][1]["license"]), ("ann", "CC BY-SA 4.0"))
        self.assertNotIn("credit", m["panos"][0])
        self.assertEqual([st.get("far", False) for st in m["steps"]], [False, True, True, False])
        self.assertTrue(all(st["clip"] is None and st["rev"] is None for st in m["steps"]))
        self.assertTrue(any("Mapillary" in a for a in m["attribution"]))

    def test_a_contributor_photosphere_at_a_stop_names_its_photographer(self):
        def mutate(pkg):
            p = pkg["panos"][2]
            p.update(contributor=True, credit="© Cloudprint P. C.")
            pkg["rail"]["stops"] = [{"title": "Tower", "s": p["s"], "lat": p["lat"], "lon": p["lon"] + 3e-5,
                                     "dwellPano": {"panoId": p["id"], "heading": 90.0, "pitch": 20.0, "lineOfSight": True,
                                                   "contributor": True, "author": "Cloudprint P. C.",
                                                   "headingTrusted": False}}]
        m = self.export("drone-led", [30.0, 90.0], mutate=mutate)
        self.assertEqual((m["panos"][2]["contributor"], m["panos"][2]["credit"]), (True, "Cloudprint P. C."))
        self.assertNotIn("contributor", m["panos"][0])
        st = m["stops"][0]
        self.assertEqual((st["pano"], st["heading"], st["contributor"], st["author"], st["headingTrusted"]),
                         (2, 90.0, True, "Cloudprint P. C.", False))
        self.assertIn("Imagery: Street View contributors' photospheres: Cloudprint P. C.", m["attribution"])

    def test_a_spur_step_is_flagged_and_every_stop_has_both_points(self):
        def mutate(pkg):
            p = pkg["panos"][2]
            pkg["rail"]["spurs"] = [{"s0": 15.0, "s1": 60.0, "stopId": "tower", "mode": "foot"}]
            pkg["rail"]["stops"] = [
                {"id": "tower", "title": "Tower", "s": p["s"], "lat": p["lat"] + 1e-4, "lon": p["lon"],
                 "standLat": p["lat"], "standLon": p["lon"], "reachM": 11.1, "approach": "spur", "spurM": 22.5},
                {"id": "old", "title": "Old rail", "s": 50.0, "lat": 39.3006, "lon": -76.6001}]
        m = self.export("drone-led", [20.0, 10.0, 30.0], mutate=mutate)  # panos at s 0, 20, 30, 60
        self.assertEqual([st.get("spur", False) for st in m["steps"]], [False, True, True])
        self.assertEqual(m["steps"][1]["spurStopId"], "tower")
        a, b = m["stops"]
        self.assertEqual((a["approach"], a["reachM"], a["spurM"]), ("spur", 11.1, 22.5))
        self.assertNotEqual((a["lat"], a["lon"]), (a["standLat"], a["standLon"]))
        self.assertAlmostEqual(b["standLat"], 39.3 + 50.0 * 1e-5, places=6)  # the route at s 50
        self.assertEqual((b["lat"], b["lon"]), (39.3006, -76.6001))
        self.assertEqual(m["spurs"][0]["stopId"], "tower")
        self.assertEqual([st["id"] for st in m["stops"]], ["tower", "old"])  # the player matches spurs by it

    # The published Kardamyli ride (2026-11-19): each stop's s, and the s of the panorama its dwell pick named (the
    # only one its package had near it) with that pick's line of sight. The tour drove past each place and paused at
    # the pick, 429, 202, 50 (back), 140 and 684 m off.
    KARDAMYLI = [("Mourtzinos Tower", 580.0, 1009.0, False), ("Fermor house", 3395.0, 3596.7, True),
                 ("Leuktron Castle", 9870.0, 9820.5, True), ("Tower of capetan Christeas", 15425.0, 15565.4, False),
                 ("Mani Folklore Collection", 20465.0, 21148.9, True)]

    def kardamyli(self, pkg, near=None):
        """The package: a pano at each end and at each pick (and at near, if given); the five stops."""
        xs = sorted({0.0, 22000.0, *(x[2] for x in self.KARDAMYLI), *([near] if near else [])})
        pkg["panos"] = [{"id": f"p{x:g}", "file": "panos/x.jpg", "lat": 39.3 + x * 1e-5, "lon": -76.6, "s": x,
                         "capturedAt": "2025-05", "provider": "streetview", "width": 4096} for x in xs]
        pkg["rail"]["stops"] = [{"id": f"st{i}", "title": t, "s": s_, "lat": 39.3 + s_ * 1e-5, "lon": -76.5999,
                                 "dwellPano": {"panoId": f"p{p_:g}", "heading": 270.0, "pitch": 3.0, "lineOfSight": los,
                                               "distM": 99.0}}
                                for i, (t, s_, p_, los) in enumerate(self.KARDAMYLI)]

    def test_kardamylis_stops_are_held_at_their_own_s_with_the_picks_as_views(self):
        m = self.export("drone-led", [22000.0], mutate=self.kardamyli)
        ids = [p["id"] for p in m["panos"]]
        self.assertEqual([st["s"] for st in m["stops"]], [580.0, 3395.0, 9870.0, 15425.0, 20465.0])
        self.assertEqual([st["pano"] for st in m["stops"]], [None] * 5, "no panorama within 30 m of any of them")
        views = [st["viewPano"] for st in m["stops"]]
        self.assertEqual([None if v is None else ids[v] for v in views], [None, "p3596.7", "p9820.5", None, "p21148.9"])
        self.assertEqual([None if v is None else m["panos"][v]["s"] for v in views], [None, 3596.7, 9820.5, None, 21148.9])
        self.assertEqual((m["stops"][1]["viewHeading"], m["stops"][1]["viewPitch"], m["stops"][1]["viewDistM"]), (270.0, 3.0, 99.0))
        self.assertNotIn("viewHeading", m["stops"][0])
        self.assertTrue(all(st["heading"] is None and st["lineOfSight"] is None for st in m["stops"]))

    def test_a_pick_within_reach_is_the_stops_own_panorama(self):
        def mutate(pkg):
            self.kardamyli(pkg, near=9850.0)
            pkg["rail"]["stops"][2]["dwellPano"]["panoId"] = "p9850"  # 20 m short of Leuktron's s
        m = self.export("drone-led", [22000.0], mutate=mutate)
        st = m["stops"][2]
        self.assertEqual((m["panos"][st["pano"]]["s"], st["heading"], st["lineOfSight"], st["viewPano"]),
                         (9850.0, 270.0, True, None))

    def test_kardamylis_clock_dwells_at_the_stops_in_both_layouts(self):
        from engine import timeline as TL
        pkg = {"rail": {"samples": [{"s": float(x), "lat": 39.3 + x * 1e-5, "lon": -76.6, "heading": 0.0, "forward": 0.0}
                                    for x in range(0, 22001, 5)], "stops": []}}
        self.kardamyli(pkg)
        pano_s = [p["s"] for p in pkg["panos"]]
        ids = [p["id"] for p in pkg["panos"]]
        for route_clock in (True, False):
            tl = TL.build(pkg["rail"], pano_s, fps=10, cruise=10.0, accel=1.0, pano_ids=ids, route_clock=route_clock)
            got = sorted({(f.stop, round(f.s, 1)) for f in tl.frames if f.phase == "dwell"})
            self.assertEqual(got, [(0, 580.0), (1, 3395.0), (2, 9870.0), (3, 15425.0), (4, 20465.0)], route_clock)
            self.assertTrue(all(st.unfilmed for st in tl.stops), "no panorama within reach of any: a story card")

    def test_the_credits_are_the_tours_own(self):
        # The Greek ride credited Explore Baltimore Heritage (2026-11-19): the manifest takes the package's own lines.
        def greek(pkg):
            pkg["attribution"] = ["Imagery: © Google Street View (dates per panorama)",
                                  "Route and map data © OpenStreetMap contributors (ODbL)",
                                  "Stop texts: Wikipedia (CC BY-SA 4.0), linked per stop"]
        m = self.export("drone-led", [30.0], mutate=greek)
        self.assertNotIn("Stories: Explore Baltimore Heritage", m["attribution"])
        self.assertEqual(m["attribution"][-2:], ["Route and map data © OpenStreetMap contributors (ODbL)",
                                                 "Stop texts: Wikipedia (CC BY-SA 4.0), linked per stop"])
        self.assertEqual(sum(a.startswith("Imagery: ") and "Google" in a for a in m["attribution"]), 1)
        from engine import webexport as WE  # a package without its own lines: what its stops' sources say
        self.assertEqual(WE.tour_credits({"rail": {"stops": [{"source": "Explore Baltimore Heritage"}, {"source": "Wikipedia"}]}}),
                         ["Map data © OpenStreetMap contributors (ODbL)", "Stories: Explore Baltimore Heritage",
                          "Stop texts: Wikipedia (CC BY-SA 4.0)"])
        self.assertEqual(WE.tour_credits({"rail": {"stops": [{"source": "OpenStreetMap"}]}}),
                         ["Map data © OpenStreetMap contributors (ODbL)", "Stop features: OpenStreetMap contributors (ODbL)"])

    def test_the_inset_is_a_list_of_its_own(self):
        # worker1's inset (2026-11-21): the dense street-level panoramas in inset.json, manifest.panos left as it is.
        import cv2
        import numpy as np
        from engine import webexport as WE
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name)
        samples = [{"s": float(x), "lat": 39.3 + x * 1e-5, "lon": -76.6, "heading": 0.0} for x in range(0, 406, 5)]
        rail = {"slug": "t", "title": "T", "samples": samples, "stops": [],
                "spurs": [{"s0": 200.0, "s1": 300.0, "stopId": "x", "mode": "foot"}]}
        panos = [{"id": "p0", "file": "panos/p0.jpg", "lat": 39.3, "lon": -76.6, "s": 0.0, "width": 4096}]
        (data / "packages" / "t-streetview").mkdir(parents=True)
        (data / "packages" / "t-streetview" / "package.json").write_text(
            json.dumps({"rail": rail, "panos": panos, "layout": "drone-led"}), encoding="utf-8")
        dd = data / "packages" / "t-dense-streetview"
        (dd / "panos").mkdir(parents=True)
        dense = []
        for i, (x, extra) in enumerate([(0.0, {}), (20.0, {}), (230.0, {"contributor": True, "credit": "© Ann"}),
                                        (250.0, {})]):
            cv2.imwrite(str(dd / "panos" / f"d{i}.jpg"), np.zeros((100, 200, 3), np.uint8))
            dense.append({"id": f"d{i}", "file": f"panos/d{i}.jpg", "lat": 39.3 + x * 1e-5, "lon": -76.6, "s": x,
                          "offsetM": 1.0, "centerHeading": 0.0, "capturedAt": "2025-05", "width": 200,
                          "provider": "streetview", **extra})
        (dd / "package.json").write_text(json.dumps({"rail": rail, "panos": dense}), encoding="utf-8")
        old = data / "web" / "t"  # a tour from before 2026-11-24: the unversioned inset, removed by the new export
        (old / "inset").mkdir(parents=True)
        (old / "inset" / "0000.jpg").write_bytes(b"x")
        (old / "inset.json").write_text("{}", encoding="utf-8")
        with mock.patch("engine.insetfiles.version", return_value="20261124T120000"):
            out = WE.export("t-streetview", data, None, {"inset", "manifest"}, drone=False, narration_wavs=[])
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["inset"], {"file": "inset-20261124T120000.json", "count": 4, "spacingM": 20.0})
        self.assertEqual(len(m["panos"]), 1, "manifest.panos stays as it was")
        self.assertEqual(sorted(p.name for p in out.iterdir() if p.name.startswith("inset")),
                         ["inset-20261124T120000", "inset-20261124T120000.json", "inset-lo-20261124T120000"])
        doc = json.loads((out / "inset-20261124T120000.json").read_text(encoding="utf-8"))
        self.assertEqual((doc["panos"][1]["file"], doc["panos"][1]["lo"]),
                         ("inset-20261124T120000/0001.jpg", "inset-lo-20261124T120000/0001.jpg"))
        self.assertEqual([e["s"] for e in doc["panos"]], [0.0, 20.0, 230.0, 250.0])
        self.assertEqual(doc["gaps"], [{"s0": 20.0, "s1": 230.0}])
        on_spur = doc["panos"][2]
        self.assertEqual((on_spur["sBack"], on_spur["credit"], on_spur["headingTrusted"]), (270.0, "Ann", False))
        self.assertNotIn("sBack", doc["panos"][1])
        self.assertTrue(all((out / e["file"]).exists() and (out / e["lo"]).exists() for e in doc["panos"]))
        self.assertEqual(cv2.imread(str(out / doc["panos"][0]["lo"])).shape[:2], (512, 1024))
        self.assertEqual(cv2.imread(str(out / doc["panos"][0]["file"])).shape[:2], (2048, 4096))
        self.assertIn("Imagery: Street View contributors' photospheres: Ann", m["attribution"])  # the inset's too
        # The next publish: a new version, the old one gone locally, the manifest naming the new list; a manifest-only
        # export afterwards keeps naming it.
        with mock.patch("engine.insetfiles.version", return_value="20261125T080000"):
            WE.export("t-streetview", data, None, {"inset", "manifest"}, drone=False, narration_wavs=[])
        self.assertEqual(sorted(p.name for p in out.iterdir() if p.name.startswith("inset")),
                         ["inset-20261125T080000", "inset-20261125T080000.json", "inset-lo-20261125T080000"])
        WE.export("t-streetview", data, None, {"manifest"}, drone=False, narration_wavs=[])
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["inset"]["file"], "inset-20261125T080000.json")
        self.assertIn("Imagery: Street View contributors' photospheres: Ann", m["attribution"])

    def test_msfs_ground_from_the_probe_readings(self):
        # Compass option A (2026-11-24): the bridge's ground probe readings in the journey folder become
        # ground-<v>.json, named by the manifest; a manifest-only export keeps naming it.
        from engine import webexport as WE
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name)
        samples = [{"s": float(x), "lat": 36.8 + x * 1e-5, "lon": 22.3, "heading": 0.0} for x in range(0, 406, 5)]
        rail = {"slug": "t", "title": "T", "samples": samples, "stops": [], "heightDatum": {"geoidOffsetM": 25.0}}
        (data / "packages" / "t-streetview").mkdir(parents=True)
        (data / "packages" / "t-streetview" / "package.json").write_text(
            json.dumps({"rail": rail, "panos": [{"id": "p0", "file": "panos/p0.jpg", "lat": 36.8, "lon": 22.3, "s": 0.0}],
                        "layout": "drone-led"}), encoding="utf-8")
        (data / "web" / "t" / "drone").mkdir(parents=True)
        (data / "web" / "t" / "drone" / "track.json").write_text(json.dumps(
            {"format": "vtour-drone-track/1", "fps": 60, "rows": [], "route": [[x, 36.8 + x * 1e-5, 22.3, 100.0] for x in range(0, 406, 5)]}),
            encoding="utf-8")
        (data / "journeys" / "t").mkdir(parents=True)
        (data / "journeys" / "t" / "camera-msfs-chase-v2.s0-400.bridge.probes.csv").write_text(
            "s,lat,lon,simGroundM,acLat,acLon,acAltM,t,try\n" + "".join(f"{x},36.8,22.3,{62.0 if 100 <= x <= 300 else 75.0},36.8,22.3,1600,0,1\n"
                                                                     for x in range(0, 401, 20)), encoding="utf-8")
        with mock.patch("engine.simground.time.strftime", return_value="20261124T120000"):
            out = WE.export("t-streetview", data, None, {"ground", "manifest"}, drone=False, narration_wavs=[])
        m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["ground"]["file"], "ground-20261124T120000.json")
        doc = json.loads((out / m["ground"]["file"]).read_text(encoding="utf-8"))
        self.assertAlmostEqual(doc["dzM"][10], -13.0, delta=0.1)   # s 200: 62 + 25 - 100
        self.assertAlmostEqual(doc["dzM"][1], 0.0, delta=0.1)      # s 20: 75 + 25 - 100
        WE.export("t-streetview", data, None, {"manifest"}, drone=False, narration_wavs=[])
        self.assertEqual(json.loads((out / "manifest.json").read_text(encoding="utf-8"))["ground"]["file"], m["ground"]["file"])

    def test_a_full_tour_keeps_the_clip_of_a_long_step(self):
        # Canton's gap crossings are part of the film the owner accepted: a 70 m step keeps its clip, no `far`.
        m = self.export(None, [10.0, 70.0, 10.0], clips=True)
        self.assertEqual(m["layout"], "street")
        self.assertEqual([st["clip"] for st in m["steps"]], ["steps/000.mp4", "steps/001.mp4", "steps/002.mp4"])
        self.assertEqual(m["steps"][1]["rev"], "steps/001r.mp4")
        self.assertFalse(any("far" in st for st in m["steps"]))

    def test_a_street_tour_says_street(self):
        m = self.export(None, [10.0, 10.0])
        self.assertEqual(m["layout"], "street")
        self.assertFalse(any(st.get("far") for st in m["steps"]))


if __name__ == "__main__":
    unittest.main()
