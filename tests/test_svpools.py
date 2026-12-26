"""Google's free Street View pools (engine/svpools.py): ledgers, stops, plans, the tiles and static stitchers and the
fetch loop, all with fakes (no network, no Google request). python -m unittest tests.test_svpools"""
import json
import math
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from engine import svpools as SP


def pattern_equirect(w=1024):
    """A test panorama: a different colour per 45-degree heading band, latitude stripes and a few marks."""
    h = w // 2
    img = np.zeros((h, w, 3), np.uint8)
    for k in range(8):
        img[:, k * w // 8:(k + 1) * w // 8] = ((k * 30) % 255, (k * 70 + 40) % 255, (255 - k * 25) % 255)
    for r in range(0, h, h // 16):
        img[r:r + 3] = (255, 255, 255)
    cv2.circle(img, (w // 2, h // 4), 20, (0, 0, 0), -1)        # north, up
    cv2.circle(img, (w * 3 // 4, h * 3 // 4), 20, (0, 0, 255), -1)  # east, down
    return img


def render_view(eq, heading, pitch, size=640, fov=SP.STATIC_FOV):
    """A pinhole view of a north-centred equirect, with svpools' own camera model (the inverse of its stitch)."""
    f = (size / 2) / math.tan(math.radians(fov / 2))
    u, v = np.meshgrid(np.arange(size) + 0.5 - size / 2, np.arange(size) + 0.5 - size / 2)
    fwd, right, up = SP._basis(heading, pitch)
    d = fwd[None, None] * f + right[None, None] * u[..., None] - up[None, None] * v[..., None]
    d /= np.linalg.norm(d, axis=-1, keepdims=True)
    lon = np.arctan2(d[..., 0], d[..., 1])
    lat = np.arcsin(np.clip(d[..., 2], -1, 1))
    H, W = eq.shape[:2]
    mx = ((lon / (2 * np.pi) + 0.5) % 1.0) * W - 0.5
    my = (0.5 - lat / np.pi) * H - 0.5
    return cv2.remap(eq, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


def png(img):
    return cv2.imencode(".png", img)[1].tobytes()


class Ledgers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.day = ["2026-11-18"]
        self.lg = SP.Ledger("tiles", Path(self.tmp.name) / "tiles.json", clock=lambda: self.day[0])

    def tearDown(self):
        self.tmp.cleanup()

    def test_month_and_day_stops(self):
        self.lg.record(13_000, "a")
        self.assertEqual(self.lg.used(), (13_000, 13_000))
        self.assertTrue(self.lg.room(500))
        self.assertFalse(self.lg.room(501))  # the day's 13,500 stop
        self.day[0] = "2026-11-19"
        self.assertEqual(self.lg.used(), (13_000, 0))
        self.assertTrue(self.lg.room(13_500))
        for d in range(20, 27):  # fill the month to 89,990
            self.day[0] = f"2026-11-{d}"
            self.lg.record(11_000)
        self.day[0] = "2026-11-28"
        self.assertEqual(self.lg.used()[0], 90_000)
        self.assertFalse(self.lg.room(1))  # the month's 90,000 stop
        self.day[0] = "2026-12-01"
        self.assertEqual(self.lg.used(), (0, 0))  # a new month

    def test_static_has_no_day_stop(self):
        lg = SP.Ledger("static", Path(self.tmp.name) / "static.json", clock=lambda: "2026-11-18")
        lg.record(8_995)
        self.assertTrue(lg.room(5))
        self.assertFalse(lg.room(6))
        self.assertIsNone(lg.left()[1])


class Plans(unittest.TestCase):
    def pools(self, dyn=10, tiles_month=5 * 32, tiles_today=2 * 32, static=3 * 6):
        class L:
            def __init__(s, pool, m, t):
                s.stops, s._m, s._t = SP.STOPS[pool], m, t

            def used(s):
                return s._m, s._t

            def left(s):
                return (s.stops["month"] - s._m, None if s.stops["day"] is None else s.stops["day"] - s._t)
        return SP.allowance(4000 - dyn, 4000, {
            "tiles": L("tiles", 90_000 - tiles_month, 13_500 - tiles_today), "static": L("static", 9_000 - static, 0)})

    def test_allowance_and_order(self):
        p = self.pools()
        self.assertEqual([p[k]["freePanos"] for k in SP.ORDER], [10, 5, 3])
        self.assertEqual(p["tiles"]["freePanosToday"], 2)
        steps, left = SP.plan(20, p)
        self.assertEqual(steps, [{"pool": "dynamic", "panos": 10}, {"pool": "tiles", "panos": 5}, {"pool": "static", "panos": 3}])
        self.assertEqual(left, 2)
        steps, left = SP.plan(20, p, today_only=True)  # tiles: today's room only
        self.assertEqual([s["panos"] for s in steps], [10, 2, 3])
        self.assertEqual(left, 5)

    def test_assign_keeps_route_order(self):
        missing = [{"panoId": f"p{i}"} for i in range(16)]
        share = SP.assign(missing, self.pools())
        self.assertEqual([c["panoId"] for c in share["dynamic"]], [f"p{i}" for i in range(10)])
        self.assertEqual([c["panoId"] for c in share["tiles"]], ["p10", "p11"])
        self.assertEqual([c["panoId"] for c in share["static"]], ["p12", "p13", "p14"])
        self.assertEqual([c["panoId"] for c in share["left"]], ["p15"])


class FakeTiles:
    def __init__(self, meta, by_place=None):
        self.m, self.by_place, self.calls = meta, by_place, []

    def meta(self, lat=None, lng=None, radius=None, pano=None):
        self.calls.append(("meta", pano or (lat, lng)))
        if pano:
            return self.m if self.m.get("panoId") == pano else {}
        return self.by_place or {}

    def session(self):
        return "S"


class TilesProvider(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lg = SP.Ledger("tiles", Path(self.tmp.name) / "tiles.json", clock=lambda: "2026-11-18")
        self.eq = pattern_equirect(4096)
        self.meta = {"panoId": "P", "imageWidth": 16384, "imageHeight": 8192, "tileWidth": 512, "tileHeight": 512,
                     "heading": 0.0, "tilt": 90.0, "roll": 0.0, "date": "2026-08", "lat": 39.29, "lng": -76.61}

    def tearDown(self):
        self.tmp.cleanup()

    def tile_get(self, fail_at=None):
        self.got = []

        def get(url, params, timeout=30):
            self.got.append(url)
            if fail_at is not None and len(self.got) == fail_at:
                return 500, b""
            z, x, y = (int(v) for v in url.rsplit("/", 3)[1:])
            return 200, png(self.eq[y * 512:(y + 1) * 512, x * 512:(x + 1) * 512])
        return get

    def test_32_tiles_stitched_back(self):
        img, info = SP.fetch_tiles("P", "K", self.lg, session=FakeTiles(self.meta), get=self.tile_get())
        self.assertEqual(len(self.got), 32)
        self.assertEqual(info["requests"], 32)
        self.assertEqual(self.lg.used(), (32, 32))
        self.assertEqual(img.shape, (2048, 4096, 3))
        self.assertLess(float(np.abs(img.astype(int) - self.eq.astype(int)).mean()), 1.5)
        self.assertEqual(info["centerHeading"], 0.0)

    def test_no_room_no_request(self):
        self.lg.record(13_480)
        with self.assertRaises(SP.PoolClosed):
            SP.fetch_tiles("P", "K", self.lg, session=FakeTiles(self.meta), get=self.tile_get())
        self.assertEqual(self.got, [])
        self.assertEqual(self.lg.used(), (13_480, 13_480))

    def test_a_failed_tile_counts_and_raises(self):
        with self.assertRaises(RuntimeError):
            SP.fetch_tiles("P", "K", self.lg, session=FakeTiles(self.meta), get=self.tile_get(fail_at=7))
        self.assertEqual(self.lg.used()[0], 32)  # every request made is counted, the failed one too
        self.assertEqual(json.loads(self.lg.path.read_text())["panos"], [])  # not recorded as a pano fetched

    def test_refused_tiles_are_not_counted(self):
        """Google's quota answering 429 (2026-11-24, its day not over yet): a refused tile is not served or billed,
        so not counted; the tiles answered are."""
        got = []

        def get(url, params, timeout=30):
            got.append(url)
            if len(got) > 9:
                return 429, b""
            z, x, y = (int(v) for v in url.rsplit("/", 3)[1:])
            return 200, png(self.eq[y * 512:(y + 1) * 512, x * 512:(x + 1) * 512])
        with self.assertRaises(RuntimeError):
            SP.fetch_tiles("P", "K", self.lg, session=FakeTiles(self.meta), get=get)
        self.assertEqual(len(got), 32)
        self.assertEqual(self.lg.used(), (9, 9))
        self.assertEqual(json.loads(self.lg.path.read_text())["panos"], [])

    def test_an_unknown_id_is_found_by_place(self):
        other = dict(self.meta, panoId="Q")
        img, info = SP.fetch_tiles("P", "K", self.lg, session=FakeTiles(other, by_place=other), get=self.tile_get(),
                                   near=(39.29, -76.61))
        self.assertEqual(info["panoId"], "Q")

    def test_grid_of_a_smaller_pano(self):
        self.assertEqual(SP.tile_grid({"imageWidth": 13312, "imageHeight": 6656}), (7, 4, 3328, 1664))
        self.assertEqual(SP.tile_grid({"imageWidth": 16384, "imageHeight": 8192}), (8, 4, 4096, 2048))
        # A contributor's 7070-wide photosphere: its full image is its zoom 4 (a fixed zoom 5 took its zoom-3 tiles for
        # the top-left quarter of the image, the Mourtzinos capture of 2026-11-19), so zoom 3 is the whole of it in 28.
        self.assertEqual((SP.max_zoom({"imageWidth": 16384}), SP.max_zoom({"imageWidth": 13312}),
                          SP.max_zoom({"imageWidth": 7070})), (5, 5, 4))
        self.assertEqual(SP.tile_grid({"imageWidth": 7070, "imageHeight": 3535}, 4), (14, 7, 7070, 3535))
        self.assertEqual(SP.tile_grid({"imageWidth": 7070, "imageHeight": 3535}, 3), (7, 4, 3535, 1768))
        # The highest zoom within 32 requests: 3 for both.
        self.assertEqual(SP.tile_zoom({"imageWidth": 16384, "imageHeight": 8192}), 3)
        self.assertEqual(SP.tile_zoom({"imageWidth": 13312, "imageHeight": 6656}), 3)
        self.assertEqual(SP.tile_zoom({"imageWidth": 7070, "imageHeight": 3535}), 3)

    def test_level(self):
        eq = pattern_equirect(512)
        self.assertLess(float(np.abs(SP.level(eq, 0.0, 90.0, 0.0, 512).astype(int) - eq.astype(int)).mean()), 2.0)
        # A mosaic whose centre faces east (heading 90) comes out north-centred: rolled a quarter turn.
        east = np.roll(eq, -128, axis=1)
        self.assertLess(float(np.abs(SP.level(east, 90.0, 90.0, 0.0, 512).astype(int) - eq.astype(int)).mean()), 3.0)


class StaticProvider(unittest.TestCase):
    def test_six_faces_stitch_back_to_the_panorama(self):
        # Lightly blurred: 3 px stripes resampled twice (equirect -> 640 px faces -> equirect) differ at their
        # edges wherever they fall; the test is about the geometry (headings, pitches, the up and down faces).
        eq = cv2.GaussianBlur(pattern_equirect(2560), (0, 0), 3)
        faces = {(h, p): render_view(eq, h, p) for h, p in SP.FACES}
        got = []

        def get(url, params, timeout=30):
            got.append(params)
            return 200, png(faces[(float(params["heading"]), float(params["pitch"]))])
        with tempfile.TemporaryDirectory() as d:
            lg = SP.Ledger("static", Path(d) / "s.json", clock=lambda: "2026-11-18")
            img, info = SP.fetch_static("P", "K", lg, get=get)
            self.assertEqual(lg.used()[0], 6)
        self.assertEqual(len(got), 6)
        self.assertEqual({p["fov"] for p in got}, {"100"})
        self.assertEqual(img.shape, (1280, 2560, 3))
        err = np.abs(img.astype(int) - eq.astype(int)).mean(axis=2)
        self.assertLess(float(np.median(err)), 3.0)      # the geometry, up and down included
        self.assertLess(float((err > 60).mean()), 0.01)  # no face in the wrong place

    def test_the_logo_strip_is_never_used(self):
        size = 640
        views = []
        for h, p in SP.FACES:
            v = np.full((size, size, 3), 100, np.uint8)
            v[size - SP.STATIC_MASK_PX:] = (0, 0, 255)  # red where Google draws its logo and copyright
            views.append((h, p, v))
        out = SP.views_to_equirect(views, 1024, SP.STATIC_FOV, SP.STATIC_MASK_PX)
        red = (out[..., 2] > 200) & (out[..., 0] < 50)
        self.assertEqual(int(red.sum()), 0)


class FetchInto(unittest.TestCase):
    def test_pools_fallbacks_and_sources(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            calls = []

            def tiles(pid, key, ledger, session=None, near=None):
                calls.append(("tiles", pid))
                if pid == "b":
                    raise RuntimeError("no Map Tiles pano near it")
                if pid == "d":
                    raise SP.PoolClosed("day stop")
                return np.zeros((2048, 4096, 3), np.uint8), {"provider": "streetview-tiles", "centerHeading": 0.0,
                                                             "requests": 32, "panoId": "a2" if pid == "a" else pid}

            def static(pid, key, ledger):
                calls.append(("static", pid))
                if pid == "e":
                    raise SP.PoolClosed("month stop")
                return np.zeros((1280, 2560, 3), np.uint8), {"provider": "streetview-static", "centerHeading": 0.0, "requests": 6}
            cands = [{"panoId": x, "lat": 39.29, "lon": -76.61} for x in "abcde"]
            done, left = SP.fetch_into(cands, "tiles", d / "panos", d / "sources.json", "K", ledgers={"tiles": None, "static": None},
                                       fetch={"tiles": tiles, "static": static}, log=lambda m: None)
            src = json.loads((d / "sources.json").read_text())
            self.assertEqual([c["panoId"] for c in done], ["a", "b", "c", "d"])
            self.assertEqual([c["panoId"] for c in left], ["e"])
            self.assertEqual(src["a"]["provider"], "streetview-tiles")
            self.assertEqual(src["a"]["sourcePanoId"], "a2")
            self.assertEqual(src["b"]["provider"], "streetview-static")  # tiles failed: static took it
            self.assertEqual((src["d"]["provider"], src["d"]["width"]), ("streetview-static", 2560))  # tiles closed
            self.assertNotIn(("tiles", "e"), calls)  # a closed pool is not asked again
            self.assertTrue((d / "panos" / "a.jpg").exists())
            self.assertFalse((d / "panos" / "e.jpg").exists())




class QuotaDay(unittest.TestCase):
    """Google's quota day and month are US Pacific (engine/quotaday.py); the ledgers' day is it."""

    def utc(self, s):
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00"))

    def test_the_day_turns_at_pacific_midnight(self):
        from engine import quotaday as QD
        self.assertEqual(QD.today(self.utc("2026-11-24T05:13:00Z")), "2026-11-23")   # 00:13 EST: Google's 23rd
        self.assertEqual(QD.today(self.utc("2026-11-24T07:59:59Z")), "2026-11-23")
        self.assertEqual(QD.today(self.utc("2026-11-24T08:00:00Z")), "2026-11-24")   # 03:00 EST
        self.assertEqual(QD.month(self.utc("2026-12-01T07:59:00Z")), "2026-11")
        self.assertEqual(QD.month(self.utc("2026-12-01T08:00:00Z")), "2026-12")

    def test_daylight_time(self):
        from engine import quotaday as QD
        self.assertEqual(QD.offset_hours(self.utc("2026-03-08T09:59:00Z")), -8)      # second Sunday of March
        self.assertEqual(QD.offset_hours(self.utc("2026-03-08T10:00:00Z")), -7)
        self.assertEqual(QD.offset_hours(self.utc("2026-11-01T08:59:00Z")), -7)      # first Sunday of November
        self.assertEqual(QD.offset_hours(self.utc("2026-11-01T09:00:00Z")), -8)
        self.assertEqual(QD.today(self.utc("2026-07-01T06:59:00Z")), "2026-06-30")   # 23:59 PDT
        self.assertEqual(QD.today(self.utc("2026-07-01T07:00:00Z")), "2026-07-01")

    def test_month_of_a_stamp(self):
        from engine import quotaday as QD
        self.assertEqual(QD.month_of("2026-12-01T05:00:00.000Z"), "2026-11")
        self.assertEqual(QD.month_of("2026-12-01T08:59:00+01:00"), "2026-11")   # 23:59 PST
        self.assertEqual(QD.month_of("2026-12-01"), "2026-12")                       # a plain date as it reads
        self.assertEqual(QD.month_of(""), "")

    def test_the_ledgers_day_is_google_s(self):
        from engine import quotaday as QD
        self.assertEqual(SP.today(), QD.today())
        self.assertIs(SP.Ledger("tiles", Path("x.json")).clock, SP.today)

    def test_dynamic_loads_by_pacific_month(self):
        import json as J
        from unittest import mock
        from engine import budget as B
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run = root / "data" / "passes" / "a-to-b"
            run.mkdir(parents=True)
            (run / "capture-log.json").write_text(J.dumps({"startedAt": "2026-12-01T05:00:00.000Z",
                                                           "panos": [{"status": "OK"}] * 3}), encoding="utf-8")
            with mock.patch.object(B, "ROOT", root), mock.patch.object(B, "SHARED", root),                     mock.patch.object(B, "LEDGER", root / "none.json"):
                self.assertEqual(B.month_to_date("2026-11")["loads"], 3)              # 21:00 PST on Nov 30
                self.assertEqual(B.month_to_date("2026-12")["loads"], 0)


if __name__ == "__main__":
    unittest.main()
