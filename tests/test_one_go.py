"""One Go approves a whole tour (the owner, 2026-11-23): the review carries the stops and the plan; a Go with an
`approval` never waits for approval again: the drone flight is queued (waiting_for_flight) and finished by the film,
a paid step past its cap is skipped with a note, only a drone amount past the 1.3x stop or the manager's hold holds
it. A fake tourgen; no network.

    .venv\\Scripts\\python -m unittest tests.test_one_go -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import tourd as T  # noqa: E402
from tests.test_tourd import FakeFirestore, fake_tourgen, new_request, ready_for_go, runner  # noqa: E402

ONE_GO_TOURGEN = textwrap.dedent("""
    import json, sys
    job = json.load(open(sys.argv[1], encoding="utf-8"))
    st = sys.argv[sys.argv.index("--status") + 1]
    def put(**r):
        with open(st, "a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\\n")
    ap = job.get("approvals") or {}
    opts = job.get("options") or {}
    put(key="streetview", state="done", detail="panoramas")
    if opts.get("clips"):
        if float(ap.get("clipsUsd") or 0) < 3.0:
            put(key="clips", state="blocked", detail="needs approval of $3.00", needUsd=3.0)
        else:
            put(key="clips", state="done", detail="clips")
    else:
        put(key="clips", state="skipped", detail="not chosen")
    led = opts.get("streetview") == "stops"
    if not opts.get("drone", True):
        put(key="drone", state="skipped", detail="not chosen")
    elif job.get("testFilmIn"):
        put(key="drone", state="done", detail="film chase.mp4")
    else:
        need = float(job.get("testDroneNeed") or 1.0)
        if float(ap.get("droneUsd") or 0) + 1e-9 < need:
            put(key="drone", state="blocked", detail=f"needs approval of ${need:.2f}; queued for the manager", needUsd=need)
        else:
            put(key="drone", state="blocked", detail="chase path written (journeys/x/camera-msfs-chase-v2.csv); queued for the manager")
    if led and not job.get("testFilmIn"):
        for k in ("package", "upload", "library"):
            put(key=k, state="pending", detail="waiting for the drone film")
        sys.exit(0)
    for k in ("package", "upload", "library"):
        put(key=k, state="done", detail=k)
    put(key="result", slug=job["slug"], title=job["title"])
""")

LED = {"streetview": "stops", "drone": True}


def approval(drone=1.0, stop=None, clips=0.0, total=10.0, removed=()):
    return {"v": 1, "droneUsd": drone, "droneStopUsd": stop if stop is not None else round(drone * 1.3, 2),
            "clipsUsd": clips, "totalUsd": total, "removedStopIds": list(removed), "at": "2026-11-23T10:00:00Z"}


class Base(unittest.TestCase):
    def setUp(self):
        from engine import tourroute
        self._saved = (T.RELAY_S, T.POLL_STATUS_S)
        T.RELAY_S, T.POLL_STATUS_S = 0.2, 0.05
        self._ports = mock.patch.object(tourroute, "port_open", return_value=False)
        self._ports.start()

    def tearDown(self):
        T.RELAY_S, T.POLL_STATUS_S = self._saved
        self._ports.stop()

    def mk(self, fs, tmp, **kw):
        root = Path(tmp) / "tourgen-root"
        if not root.exists():
            root = fake_tourgen(tmp)
        (root / "engine" / "tourgen.py").write_text(ONE_GO_TOURGEN, encoding="utf-8")
        return runner(fs, tmp, tourgen_root=root, shared=Path(tmp) / "shared", **kw)

    def go(self, tmp, fs, options=LED, ap=None, **extra):
        ready_for_go(fs, tmp)
        fs.docs["tourRequests/req1"]["data"].update(options=options, approval=ap or approval(), **extra)
        r = self.mk(fs, tmp)
        r.poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        return r, d, {s["key"]: s for s in d["stages"]}


class Clean(unittest.TestCase):
    BASE = {"from": {"text": "A"}, "to": {"text": "B"}, "mode": "ride", "selectedStopIds": ["wp-1", "wp-2", "wp-3"]}

    def test_approval(self):
        req = T.clean({**self.BASE, "options": LED, "approval": approval(drone=5.47, stop=0, removed=["wp-2"])})
        self.assertEqual(req["selectedStopIds"], ["wp-1", "wp-3"])         # the stops removed in the review are dropped
        self.assertEqual(req["approval"]["droneStopUsd"], 7.11)            # 1.3x when the app left it out
        self.assertEqual(req["approvals"]["droneUsd"], 7.11)               # tourgen may go up to the stop
        self.assertEqual(req["approvals"]["clipsUsd"], 0.0)
        full = T.clean({**self.BASE, "options": {"streetview": "full"}, "approval": approval()})
        self.assertFalse(full["options"]["clips"])                          # clips: an explicit opt-in
        full = T.clean({**self.BASE, "options": {"streetview": "full", "clips": True}, "approval": approval(clips=0)})
        self.assertFalse(full["options"]["clips"])                          # not approved: off
        full = T.clean({**self.BASE, "options": {"streetview": "full", "clips": True}, "approval": approval(clips=3.0)})
        self.assertTrue(full["options"]["clips"])
        old = T.clean({**self.BASE, "options": {"streetview": "full"}})
        self.assertTrue(old["options"]["clips"])                            # a Go without approval: as before
        self.assertIsNone(old["approval"])
        for bad in ("yes", {"removedStopIds": ["no spaces allowed"]}, {"droneUsd": 5000}):
            with self.assertRaises(T.BadRequest):
                T.clean({**self.BASE, "approval": bad})

    def test_plan_and_stops(self):
        review = {"drone": {"usd": 5.47, "flightMin": 46.2},
                  "streetview": [{"key": "stops", "newLoads": 27, "withinFree": True, "overUsd": 0.0},
                                 {"key": "full", "newLoads": 2400, "withinFree": False, "overUsd": 1.5}],
                  "clips": {"usd": 119.55, "count": 2391, "onlyWith": ["full"]}}
        plan = T.review_plan(review, 0.0168)
        self.assertEqual(plan["drone"], {"usd": 5.47, "stopUsd": 7.11, "flightMin": 46.2})
        self.assertEqual(plan["grading"], {"spentUsd": 0.0168, "capUsd": 0.25})
        self.assertEqual(plan["videos"], {"capUsd": 2.0})
        self.assertEqual(plan["totalUsd"], {"stops": 7.49, "full": 8.99, "fullWithClips": 128.54})
        self.assertEqual(plan["clips"]["note"], "needs full Street View along the route: 2400 loads")
        go = {"path": {"points": {"coordinates": [[22.0, 36.0], [22.001, 36.0], [22.002, 36.0]]}},
              "stops": [{"id": "wp-1", "standLat": 36.0, "standLon": 22.002, "reachM": 5.0, "approach": "road", "spurM": 0}]}
        [st] = T.review_stops([{"id": "wp-1", "title": "A", "kind": "castle", "why": "w", "offRouteM": 9, "lat": 36.1, "lon": 22.0}], go)
        self.assertEqual((st["where"], st["approach"], st["reachM"]), ("on the route", "road", 5.0))
        self.assertAlmostEqual(st["s"], 179.0, delta=2)                    # at the standing point, not the place


class OneGo(Base):
    def test_queues_the_flight_and_never_asks_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st = self.go(tmp, fs, ap=approval(drone=1.0), testDroneNeed=1.2)   # tourgen's amount, within the stop
            self.assertEqual(d["status"], "waiting_for_flight")
            self.assertEqual(st["drone"]["detail"], "queued for the flight: $1.00 approved, hard stop at $1.30")
            fl = json.loads((Path(tmp) / "work" / "flights" / "req1.json").read_text(encoding="utf-8"))
            self.assertEqual((fl["request"], fl["droneUsd"], fl["stopUsd"], fl["state"], fl["attempts"]), ("req1", 1.0, 1.3, "queued", 0))
            self.assertIn("queuedAt", fl)
            self.assertNotIn("result", d)
            job = json.loads((Path(tmp) / "work" / "req1" / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(job["approvals"]["droneUsd"], 1.3)              # tourgen saw the stop, not the estimate
            # the film arrives (the manager's handoff): the runner finishes it by itself
            slug = fl["slug"]
            jdir = Path(tmp) / "shared" / "data" / "journeys" / slug
            jdir.mkdir(parents=True)
            r2 = self.mk(fs, tmp)
            # the flight record names the bridge's ground-probe readings to bring back with the recording (2026-11-24)
            (jdir / "camera-msfs-chase-v2.bridge.json").write_text("{}", encoding="utf-8")
            r2.queue_flight("req1", {"approval": {"droneUsd": 1.0, "droneStopUsd": 1.3}}, slug, "T")
            fl = json.loads((Path(tmp) / "work" / "flights" / "req1.json").read_text(encoding="utf-8"))
            self.assertEqual(fl["bringBack"], ["camera-msfs-chase-v2.bridge.probes.csv"])
            self.assertEqual(r2.poll_once(), 0)                               # no film yet: nothing to do
            (jdir / "tour-drone.json").write_text("{}", encoding="utf-8")
            fs.docs["tourRequests/req1"]["data"]["testFilmIn"] = True
            r2.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "done")
            self.assertEqual(d["result"]["slug"], slug)
            self.assertEqual({s["key"]: s["state"] for s in d["stages"]}["library"], "done")

    def test_held_past_the_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st = self.go(tmp, fs, ap=approval(drone=1.0), testDroneNeed=2.0)
            self.assertEqual(d["status"], "held")
            self.assertEqual(d["held"], {"reason": "drone estimate $2.00 is past the approved stop $1.30",
                                         "droneUsd": 2.0, "totalUsd": 11.0})          # 10 approved + $1.00 more drone
            self.assertFalse((Path(tmp) / "work" / "flights" / "req1.json").exists())
            # worker1's "Go again": a new approval from the hold's numbers releases it, keeping finished work
            calls = []
            d.update(status="go_requested", approval=approval(drone=d["held"]["droneUsd"], total=d["held"]["totalUsd"]))
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            r2 = self.mk(fs, tmp, rail_fn=lambda dd, inp: calls.append("rail") or str(Path(dd) / "rail.json"),
                         narr_fn=lambda stops, dd: calls.append("narration") or [])
            r2.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "waiting_for_flight")
            self.assertIsNone(d["held"])
            self.assertEqual(calls, [])                                             # Rail and narration not redone
            fl = json.loads((Path(tmp) / "work" / "flights" / "req1.json").read_text(encoding="utf-8"))
            self.assertEqual((fl["droneUsd"], fl["stopUsd"]), (2.0, 2.6))

    def test_held_by_the_flight_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st = self.go(tmp, fs)
            self.assertEqual(d["status"], "waiting_for_flight")
            p = Path(tmp) / "work" / "flights" / "req1.json"
            fl = json.loads(p.read_text(encoding="utf-8"))
            p.write_text(json.dumps({**fl, "state": "held", "attempts": 2, "reason": "the AirGPU machine failed twice"}),
                         encoding="utf-8")
            self.mk(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual((d["status"], d["held"]["reason"]), ("held", "the AirGPU machine failed twice"))
            # a second pass of the queue never overwrites the manager's state
            T.Runner.queue_flight(self.mk(fs, tmp), "req1", T.clean(d), fl["slug"], "t")
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["state"], "held")

    def test_caps_are_notes_not_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            fs.docs["tourRequests/req1"]["data"].update(options={"streetview": "full", "clips": True, "drone": False},
                                                        approval=approval(clips=1.0))
            r = self.mk(fs, tmp, videos_fn=lambda stops, slug, **kw: ("done", "1 of 3 stops with a default video; "
                                                                      "$2.00 judged; 4 not judged: spend cap"))
            r.video_source_fn = lambda: True
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            st = {s["key"]: s for s in d["stages"]}
            self.assertEqual(d["status"], "done")                             # not awaiting_approval
            self.assertEqual(st["clips"]["state"], "skipped")
            self.assertEqual(d["notes"], ["videos not judged: spend cap", "clips not made: past the approved $1.00"])

    def test_flights_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            r, d, st = self.go(tmp, fs)
            fdir = Path(tmp) / "work" / "flights"
            (fdir / "done1.json").write_text(json.dumps({"request": "done1", "state": "flown", "queuedAt": "2026-11-20"}),
                                             encoding="utf-8")
            (fdir / "held1.json").write_text(json.dumps({"request": "held1", "state": "held", "slug": "x", "droneUsd": 5.47,
                                                         "stopUsd": 7.11, "queuedAt": "2026-11-21T09:00:00Z", "attempts": 2,
                                                         "reason": "failed twice"}), encoding="utf-8")
            lines = r.flights()
            self.assertEqual(len(lines), 2)                                     # the flown one is not listed
            self.assertEqual(lines[0], "held1  held  x  $5.47 (stop $7.11)  queued 2026-11-21T09:00:00Z  attempts 2  failed twice")
            self.assertTrue(lines[1].startswith("req1  queued  "))

    def test_blocked_for_another_reason_is_not_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            ready_for_go(fs, tmp)
            fs.docs["tourRequests/req1"]["data"].update(options=LED, approval=approval())
            r = self.mk(fs, tmp)
            tg = Path(tmp) / "tourgen-root" / "engine" / "tourgen.py"
            tg.write_text(ONE_GO_TOURGEN.replace("chase path written (journeys/x/camera-msfs-chase-v2.csv); queued for the manager",
                                                 "another tourgen is flying it"), encoding="utf-8")
            r.poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertNotEqual(d["status"], "waiting_for_flight")
            self.assertFalse((Path(tmp) / "work" / "flights" / "req1.json").exists())

    def test_library_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            fs.put("tours/s1", {"slug": "s1", "title": "T"})
            self.mk(fs, tmp).library_notes("s1", ["videos not judged: spend cap"])
            self.assertEqual(fs.docs["tours/s1"]["data"]["notes"], ["videos not judged: spend cap"])


class ChangedStops(Base):
    def reviewed(self, tmp, fs):
        ready_for_go(fs, tmp)
        d = fs.docs["tourRequests/req1"]["data"]
        d.update(status="review_requested")
        fs.docs["tourRequests/req1"]["ut"] = fs._ut()
        self.mk(fs, tmp).poll_once()
        d = fs.docs["tourRequests/req1"]["data"]
        self.assertEqual(d["status"], "review_ready")
        self.assertTrue(d["review"]["stops"] and d["review"]["plan"]["totalUsd"])
        return d

    def test_removed_stop_within_the_total_goes_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            d = self.reviewed(tmp, fs)
            first = d["selectedStopIds"][0]
            d.update(status="go_requested", options=LED, approval=approval(total=100.0, removed=[first]))
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            self.mk(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertNotIn(first, [s["id"] for s in d["review"]["stops"]])  # re-estimated without it
            self.assertIsNone(d.get("approvalExceeded"))
            self.assertEqual(d["status"], "waiting_for_flight")

    def test_past_the_total_asks_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = FakeFirestore()
            d = self.reviewed(tmp, fs)
            d.update(status="go_requested", options=LED, approval=approval(total=0.01, removed=[d["selectedStopIds"][0]]))
            fs.docs["tourRequests/req1"]["ut"] = fs._ut()
            self.mk(fs, tmp).poll_once()
            d = fs.docs["tourRequests/req1"]["data"]
            self.assertEqual(d["status"], "review_ready")
            self.assertEqual(d["approvalExceeded"]["approvedUsd"], 0.01)
            self.assertGreater(d["approvalExceeded"]["newUsd"], 0.01)
            self.assertNotIn("stages", d)                                      # nothing ran


if __name__ == "__main__":
    unittest.main()
