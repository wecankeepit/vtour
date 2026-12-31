"""engine/cloudrender.py and engine/cloudworker/: the estimate, the split, the job's life and cleanup, the one allowance, the worker.
A fake gcloud, a fake bucket and a fake clock: nothing is created, nothing is spent, no network.

    .venv\\Scripts\\python -m unittest tests.test_cloudrender
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import cloudrender as C  # noqa: E402
from engine import tiles3d  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JID = "t0abcdefxyz"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "engine" / "cloudworker" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[f"cw_{name}"] = m
    spec.loader.exec_module(m)
    return m


class FakeRun:
    """What `gcloud` would answer, by command: keeps accounts, buckets, grants and VMs so a test can see what is left."""

    def __init__(self, now=1_800_000_000.0):
        self.cmds, self.sas, self.buckets, self.instances, self.members = [], {}, {}, {}, set()
        self.conditions = []
        self.fail, self.now = [], now
        self.quotas = {"PREEMPTIBLE_NVIDIA_L4_GPUS": (2, 0), "GPUS_ALL_REGIONS": (1, 0)}

    def flag(self, c, name):
        for x in c:
            if x.startswith(f"--{name}="):
                return x.split("=", 1)[1]
        return None

    def __call__(self, cmd, timeout=0):
        c = cmd[1:]
        self.cmds.append(c)
        text = " ".join(c)
        if any(f in text for f in self.fail):
            return 1, "", "simulated failure"
        js = lambda o: (0, json.dumps(o), "")  # noqa: E731
        iso = datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if c[:3] == ["iam", "service-accounts", "create"]:
            self.sas[f"{c[3]}@{C.PROJECT}.iam.gserviceaccount.com"] = {"email": f"{c[3]}@{C.PROJECT}.iam.gserviceaccount.com"}
        elif c[:3] == ["iam", "service-accounts", "delete"]:
            self.sas.pop(c[3], None)
        elif c[:3] == ["iam", "service-accounts", "list"]:
            return js(list(self.sas.values()))
        elif c[:3] == ["storage", "buckets", "create"]:
            self.buckets[c[3][5:]] = {"name": c[3][5:], "labels": {}, "timeCreated": iso}
        elif c[:3] == ["storage", "buckets", "update"]:
            k, v = self.flag(c, "update-labels").split("=")
            self.buckets[c[3][5:]]["labels"][k] = v
        elif c[:3] == ["storage", "buckets", "delete"]:
            self.buckets.pop(c[3][5:], None)
        elif c[:3] == ["storage", "buckets", "list"]:
            return js(list(self.buckets.values()))
        elif c[:2] == ["storage", "rm"]:
            pass
        elif c[0] == "projects" and c[1] == "add-iam-policy-binding":
            cf = self.flag(c, "condition-from-file")
            if cf:
                self.conditions.append(json.loads(Path(cf).read_text(encoding="utf-8")))
            self.members.add(self.flag(c, "member").replace("serviceAccount:", ""))
        elif c[0] == "projects" and c[1] == "remove-iam-policy-binding":
            self.members.discard(self.flag(c, "member").replace("serviceAccount:", ""))
        elif c[0] == "projects" and c[1] == "get-iam-policy":
            return js({"bindings": [{"role": "roles/serviceusage.serviceUsageConsumer", "members": [f"serviceAccount:{m}" for m in self.members]}]})
        elif c[:3] == ["compute", "images", "list"]:
            return js([{"name": "common-cu128-v20261101-ubuntu-2204"}])
        elif c[:3] == ["compute", "instances", "create"]:
            labels = dict(kv.split("=") for kv in self.flag(c, "labels").split(","))
            self.instances[c[3]] = {"name": c[3], "labels": labels, "status": "RUNNING", "creationTimestamp": iso}
        elif c[:3] == ["compute", "instances", "delete"]:
            self.instances.pop(c[3], None)
        elif c[:3] == ["compute", "instances", "list"]:
            flt = self.flag(c, "filter")
            want = flt.split("=", 1)[1] if "=" in flt else None
            return js([v for v in self.instances.values() if want is None or v["labels"].get("vtour-job") == want])
        elif c[:3] == ["compute", "regions", "describe"]:
            return js({"quotas": [{"metric": m, "limit": lim, "usage": use} for m, (lim, use) in self.quotas.items() if m.startswith("PREEMPT")]})
        elif c[:3] == ["compute", "project-info", "describe"]:
            return js({"quotas": [{"metric": m, "limit": lim, "usage": use} for m, (lim, use) in self.quotas.items() if m == "GPUS_ALL_REGIONS"]})
        return 0, "", ""

    def left_over(self):
        return {"vms": sorted(self.instances), "buckets": sorted(self.buckets), "accounts": sorted(self.sas), "grants": sorted(self.members)}


class FakeGcs:
    def __init__(self):
        self.objects = {}

    def upload(self, path, name, ctype):
        self.objects[name] = Path(path).read_bytes()

    def create_if_absent(self, name, data, ctype="application/json"):
        if name in self.objects:
            return False
        self.objects[name] = data
        return True

    def list(self, prefix):
        return sorted(n for n in self.objects if n.startswith(prefix))

    def get(self, name):
        return self.objects[name]

    def meta(self, name):
        return {"size": len(self.objects[name])} if name in self.objects else None

    def delete(self, name):
        self.objects.pop(name, None)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Estimate(unittest.TestCase):
    def test_baltimore_one_worker_matches_the_design_figures(self):
        e = C.estimate(252_078, 1)
        self.assertEqual(e["localText"], "10 h 51 min")
        self.assertEqual(e["finishText"], "5 h 58 min")
        self.assertAlmostEqual(e["speedup"], 1.82, places=2)
        self.assertEqual((e["sessions"], e["rootRequests"]), (3, 3))
        self.assertAlmostEqual(e["cloudSharePct"], 46, delta=1)
        self.assertAlmostEqual(e["usd"], 2.79, delta=0.05)
        self.assertEqual(e["capUsd"], round(e["usd"] * 1.5, 2))
        self.assertEqual(e["egressGb"], round(e["cloudFrames"] * 35_000 / 1e9, 1))
        self.assertTrue(any("not measured" in a for a in e["assumptions"]))

    def test_two_workers_finish_sooner_for_more_and_a_short_film_is_not_offered(self):
        one, two = C.estimate(252_078, 1), C.estimate(252_078, 2)
        self.assertLess(two["finishS"], one["finishS"])
        self.assertGreater(two["usd"], one["usd"])
        self.assertIsNone(C.estimate(3_000, 1))                         # shorter than 1.5 setups of PC rendering
        self.assertIsNone(C.estimate(252_078, 0))

    def test_the_price_and_the_free_egress_are_inputs(self):
        cheap = C.estimate(252_078, 1, price=0.2)
        self.assertLess(cheap["usd"], C.estimate(252_078, 1)["usd"])
        over = C.estimate(252_078, 1, egress_used_gb=99.0)              # 99 GB used this month: most of this film's ~4 GB is billable
        self.assertGreater(over["usd"], C.estimate(252_078, 1)["usd"])

    def test_options_follow_the_quota_the_allowance_and_the_gain(self):
        self.assertEqual([o["key"] for o in C.options(252_078, gpus=1, root_left=400)], ["w1"])
        self.assertEqual([o["key"] for o in C.options(252_078, gpus=2, root_left=400)], ["w1", "w2"])
        self.assertEqual(C.options(252_078, gpus=0, root_left=400), [])
        self.assertEqual([o["key"] for o in C.options(252_078, gpus=2, root_left=3)], ["w1"])   # w2 needs 4 root requests
        self.assertEqual(C.options(252_078, gpus=2, root_left=2), [])

    def test_the_review_fields_say_why_not(self):
        with tempfile.TemporaryDirectory() as t:
            lg = tiles3d.Ledger(Path(t) / "t.json", stop=900)
            sp = C.SpendLedger(Path(t) / "s.json")
            info = {"quota": {"gpus": 1}, "price": {"usdPerHour": 0.4, "source": "test"}}
            ok = C.review_fields(252_078, info, ledger=lg, spend=sp, cloud_on=True)
            self.assertTrue(ok["available"])
            self.assertEqual(ok["local"]["finishText"], "10 h 51 min")
            self.assertEqual(ok["options"][0]["workers"], 1)
            self.assertEqual(ok["rootRequests"]["left"], 900)
            self.assertEqual(ok["pricing"]["usdPerWorkerHour"], 0.4)
            self.assertEqual(C.review_fields(252_078, info, ledger=lg, spend=sp, cloud_on=False)["why"], "cloud rendering is off")
            self.assertIn("not been read", C.review_fields(252_078, None, ledger=lg, spend=sp, cloud_on=True)["why"])
            self.assertEqual(C.review_fields(252_078, {"quota": {"gpus": 0}}, ledger=lg, spend=sp, cloud_on=True)["why"], "no GPU quota")
            lg.debit(900)
            self.assertEqual(C.review_fields(252_078, info, ledger=lg, spend=sp, cloud_on=True)["why"], "the allowance has no room")
            self.assertEqual(C.review_fields(1_000, info, ledger=tiles3d.Ledger(Path(t) / "u.json"), spend=sp, cloud_on=True)["why"],
                             "the film is too short to gain")


class Split(unittest.TestCase):
    def test_an_even_interleave_that_leaves_the_first_chunk_to_the_pc(self):
        s = C.schedule(10, 0.4, 1)
        self.assertEqual(s["workers"], [[3, 5, 8, 10]])
        self.assertEqual(s["pc"], [1, 2, 4, 6, 7, 9])
        self.assertEqual(sorted(s["pc"] + s["workers"][0]), list(range(1, 11)))
        self.assertNotIn(1, s["workers"][0])

    def test_workers_take_the_clouds_chunks_in_turn_and_nothing_is_in_two_lists(self):
        s = C.schedule(281, 0.6, 3)
        flat = [i for w in s["workers"] for i in w]
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(sorted(flat + s["pc"]), list(range(1, 282)))
        self.assertEqual(s["workers"][0][:3], [x for x in sorted(flat)][0::3][:3])
        self.assertAlmostEqual(len(flat) / 281, 0.6, delta=0.01)


class Spend(unittest.TestCase):
    def test_the_ledger_keeps_each_job_and_the_months_totals(self):
        with tempfile.TemporaryDirectory() as t:
            sp = C.SpendLedger(Path(t) / "s.json")
            sp.start("tAAA", estimate={"usd": 2.0}, cap_usd=3.0, workers=1)
            sp.spent("tAAA", 0.5, 2.0)
            sp.spent("tAAA", 0.8, 3.5)                          # a running total: the month gets only the difference
            self.assertEqual(sp.job("tAAA")["spentUsd"], 0.8)
            self.assertAlmostEqual(sp.month_usd(), 0.8, places=3)
            self.assertAlmostEqual(sp.month_egress_gb(), 3.5, places=3)
            self.assertEqual(sp.job("tAAA")["capUsd"], 3.0)
            self.assertEqual(sp.job("nope"), {})


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = Path(self._t.name)
        self.run, self.gcs, self.clock = FakeRun(), FakeGcs(), Clock(self.run_now())
        self.ledger = tiles3d.Ledger(self.tmp / "tiles.json", stop=900)
        self.spend = C.SpendLedger(self.tmp / "spend.json", clock=self.clock)
        self.got = []
        self.job = self.make()

    def run_now(self):
        return 1_800_000_000.0

    def tearDown(self):
        self._t.cleanup()

    def make(self, workers=1, cap=3.0, n=10, share=0.4, **kw):
        chunk_jobs = {i: {"w": 1280, "h": 720, "views": [{"name": f"{(i - 1) * 900 + k:06d}"} for k in range(2)]} for i in range(1, n + 1)}
        return C.CloudJob(JID, workers, cap, chunk_jobs, self.tmp / "chunks", n_chunks=n, cloud_share=share, gcloud=C.Gcloud(run=self.run),
                          gcs=self.gcs, ledger=self.ledger, spend=self.spend, clock=self.clock, log=lambda *_: None,
                          on_chunk=lambda i, p: self.got.append(i), sync_fn=lambda lg: None, workdir=self.tmp / "cloud", **kw)

    def done(self, i, data=b"mp4-bytes", by="worker-0"):
        self.gcs.objects[f"chunks/{i:04d}.mp4"] = data
        self.gcs.objects[f"done/{i:04d}.json"] = json.dumps({"by": by, "index": i, "md5": hashlib.md5(data).hexdigest()}).encode()

    def test_the_allowance_is_debited_before_anything_is_created(self):
        self.job.start()
        first = self.run.cmds[0]
        self.assertEqual(first[:3], ["iam", "service-accounts", "create"])
        self.assertEqual(self.ledger.used(), 1)                          # one session, counted
        log = json.loads((self.tmp / "tiles.json").read_text(encoding="utf-8"))["log"]
        self.assertEqual(log[0]["who"], "cloudrender")

    def test_a_refusal_leaves_nothing_behind(self):
        self.ledger.debit(900)
        with self.assertRaises(C.CloudRefused):
            self.job.start()
        self.assertEqual(self.run.cmds, [])
        self.assertEqual(self.run.left_over(), {"vms": [], "buckets": [], "accounts": [], "grants": []})

    def test_what_is_made_is_narrow_labelled_spot_and_has_a_time_limit(self):
        self.job.start()
        text = [" ".join(c) for c in self.run.cmds]
        vm = next(t for t in text if t.startswith("compute instances create"))
        for flag in ("--provisioning-model=SPOT", "--instance-termination-action=DELETE", "--max-run-duration=", "--accelerator=type=nvidia-l4,count=1",
                     f"--labels=vtour-job={JID}", f"--service-account=vtour-w-{JID}@your-project-id.iam.gserviceaccount.com", "--zone=us-east1-b"):
            self.assertIn(flag, vm)
        self.assertNotIn("--key", " ".join(text))                        # no key made, no key file, anywhere
        self.assertFalse(any("keys" in t for t in text))
        grant = next(t for t in text if t.startswith("projects add-iam-policy-binding"))
        self.assertIn("your-maps-project-id", grant)                    # the allowance's project, not your-project-id
        self.assertIn("roles/serviceusage.serviceUsageConsumer", grant)
        self.assertIn("--condition-from-file=", grant)                   # not on the command line: no shell quoting of the expression
        self.assertRegex(self.run.conditions[-1]["expression"], r'^request\.time < timestamp\("\d{4}-\d\d-\d\dT[\d:]+Z"\)$')   # it expires by itself
        self.assertNotIn("roles/owner", " ".join(text))
        bucket_grant = next(t for t in text if t.startswith("storage buckets add-iam-policy-binding"))
        self.assertIn("roles/storage.objectUser", bucket_grant)
        self.assertIn(f"gs://your-project-id-vtour-{JID}", bucket_grant)
        self.assertEqual(self.run.instances[f"vtour-w-{JID}-0"]["labels"], {"vtour-job": JID})
        self.assertEqual(self.run.buckets[f"your-project-id-vtour-{JID}"]["labels"], {"vtour-job": JID})

    def test_the_bundle_carries_no_secret_and_the_job_names_the_allowances_project(self):
        self.job.start()
        names = set(self.gcs.objects)
        self.assertIn("bundle/worker.py", names)
        self.assertIn("bundle/player/scripts/mesh_capture.mjs", names)
        self.assertIn("bundle/player/scripts/browser.mjs", names)
        self.assertFalse(any(".env" in n or "key" in n.lower() for n in names))
        cfg = json.loads(self.gcs.objects["job.json"])
        self.assertEqual(cfg["quotaProject"], "your-maps-project-id")
        self.assertEqual(cfg["debitedBy"], f"cloudrender:{JID}")
        self.assertEqual(cfg["lists"], self.job.lists["workers"])
        for i in self.job.cloud_chunks():
            self.assertIn(f"chunk-jobs/{i:04d}.json", names)
        self.assertNotIn(f"chunk-jobs/{self.job.lists['pc'][0]:04d}.json", names)
        startup = (self.tmp / "cloud" / f"startup-{JID}.sh").read_text(encoding="utf-8")
        self.assertIn(f"gs://your-project-id-vtour-{JID}", startup)
        self.assertNotIn("@BUCKET@", startup)
        self.assertNotIn("api_key", startup.lower())

    def test_the_vms_own_limit_keeps_the_fleet_under_the_cap(self):
        j = self.make(workers=2, cap=0.5)
        self.assertLessEqual(j.max_run_s() / 3600 * 2 * j.price * C.OVERHEAD, 0.5 + 1e-6)
        self.assertGreaterEqual(j.max_run_s(), 1200)
        self.assertEqual(self.make(cap=100).max_run_s(), int(C.MAX_RUN_S))

    def test_a_finished_chunk_comes_home_whole_and_goes_to_the_finisher(self):
        self.job.start()
        self.done(3)
        st = self.job.poll()
        self.assertEqual(self.job.mp4(3).read_bytes(), b"mp4-bytes")
        self.assertEqual(self.got, [3])
        self.assertEqual(st["cloudDone"], 1)
        self.job.poll()
        self.assertEqual(self.got, [3])                                  # once

    def test_a_chunk_whose_md5_differs_is_left_for_the_pc(self):
        self.job.start()
        self.gcs.objects["chunks/0003.mp4"] = b"torn"
        self.gcs.objects["done/0003.json"] = json.dumps({"by": "worker-0", "index": 3, "md5": "0" * 32}).encode()
        self.job.poll()
        self.assertFalse(self.job.present(3))
        self.assertEqual(self.got, [])

    def test_the_pcs_own_marks_are_not_downloaded(self):
        self.job.start()
        self.job.mark_done_by_pc(5)
        self.assertEqual(json.loads(self.gcs.objects["done/0005.json"])["by"], "pc")
        self.job.poll()
        self.assertFalse(self.job.present(5))
        self.job.mark_done_by_pc(5)                                      # the second marker loses quietly

    def test_the_pc_steals_the_highest_chunk_the_worker_has_not_done_and_never_twice(self):
        self.job.start()
        cloud = self.job.cloud_chunks()
        self.assertEqual(self.job.next_steal(), max(cloud))
        self.assertEqual(self.job.next_steal(), sorted(cloud)[-2])
        self.job.chunks_dir.mkdir(parents=True, exist_ok=True)
        self.job.mp4(sorted(cloud)[0]).write_bytes(b"x")                   # one already home
        got = [self.job.next_steal() for _ in range(5)]
        self.assertNotIn(sorted(cloud)[0], got)
        self.assertIsNone(got[-1])

    def test_a_gone_workers_lowest_chunk_comes_first_and_a_live_workers_highest_comes_last(self):
        j = self.make(workers=2, share=0.8, n=10)
        j.start()
        w0, w1 = j.lists["workers"]
        self.assertEqual(j.gone_workers(), set())
        self.assertIsNone(j.peek_gone())
        dead = f"vtour-w-{JID}-1"
        self.run.instances.pop(dead)                                       # a Spot preemption: the VM is gone
        st = j.poll()
        self.assertEqual(st["newlyDead"], [dead])
        self.assertEqual(j.gone_workers(), {1})
        self.assertEqual(j.peek_gone(), min(w1))
        self.assertEqual(j.next_steal(), min(w1))                          # the lowest, so the finisher keeps moving
        self.assertEqual(j.next_steal(), sorted(w1)[1])
        for _ in range(len(w1) - 2):
            j.next_steal()
        self.assertEqual(j.next_steal(), max(w0))                          # then the live worker's leftovers, highest first
        self.assertEqual(j.next_steal(), sorted(w0)[-2])

    def test_a_replaced_worker_is_not_gone_until_its_replacement_dies_too(self):
        self.job.start()
        self.run.instances.pop(f"vtour-w-{JID}-0")
        self.job.poll()
        self.assertEqual(self.job.gone_workers(), {0})
        self.job.replace_dead()
        self.assertEqual(self.job.gone_workers(), set())
        self.run.instances.pop(f"vtour-w-{JID}-0r1")
        self.job.poll()
        self.assertEqual(self.job.gone_workers(), {0})

    def test_a_stalled_vm_is_deleted_logged_recorded_and_replaced_only_by_the_usual_rule(self):
        logs = []
        j = self.make(n=10, share=0.4)
        j.log = logs.append
        j.start()
        name = f"vtour-w-{JID}-0"
        self.clock.t += C.SETUP_S + 3 * j.chunk_s() + 10
        st = j.poll()
        self.assertEqual(st["newlyDead"], [name])
        self.assertNotIn(name, self.run.instances)                         # the machine is deleted, not just ignored
        self.assertEqual(st["workersAlive"], 0)
        self.assertTrue(any("deleted, stalled: no chunk for" in m for m in logs))
        rec = self.spend.job(JID)
        self.assertEqual(rec["stalled"][0]["vm"], name)
        self.assertEqual(rec["stalled"][0]["worker"], 0)
        spent = rec["spentUsd"]
        self.clock.t += 3600
        j.poll()
        self.assertEqual(self.spend.job(JID)["spentUsd"], spent)           # no more VM hours after the deletion
        self.assertEqual(j.poll()["newlyDead"], [])                        # deleted once
        self.assertEqual(j.replace_dead(), [f"vtour-w-{JID}-0r1"])         # one replacement, debited first
        self.assertEqual(self.ledger.used(), 2)
        self.clock.t += C.SETUP_S + 3 * j.chunk_s() + 10
        j.poll()                                                           # the replacement stalls too: deleted, and no second replacement
        self.assertEqual(j.replace_dead(), [])
        self.assertEqual(self.run.instances, {})
        self.assertEqual(len(self.spend.job(JID)["stalled"]), 2)

    def test_a_stalled_vm_is_not_replaced_past_the_cap(self):
        j = self.make(n=10, share=0.4, cap=0.2)
        j.start()
        self.clock.t += C.SETUP_S + 3 * j.chunk_s() + 10
        j.poll()
        self.assertEqual(self.run.instances, {})
        self.assertEqual(j.replace_dead(), [])                             # the cap cannot cover another worker hour

    def test_a_worker_that_reports_in_time_is_not_deleted(self):
        j = self.make(n=10, share=0.4)
        j.start()
        self.clock.t += C.SETUP_S + 2 * j.chunk_s()
        self.done(j.lists["workers"][0][0])
        j.poll()
        self.clock.t += 2.5 * j.chunk_s()
        self.assertEqual(j.poll()["newlyDead"], [])
        self.assertIn(f"vtour-w-{JID}-0", self.run.instances)

    def test_a_worker_with_no_news_for_three_chunk_times_counts_as_gone(self):
        j = self.make(n=10, share=0.4)
        j.start()
        three = 3 * j.chunk_s()
        self.clock.t += C.SETUP_S + three - 5                              # still inside setup plus three expected chunks
        self.assertEqual(j.gone_workers(), set())
        self.clock.t += 10
        self.assertEqual(j.gone_workers(), {0})
        self.assertEqual(j.peek_gone(), min(j.lists["workers"][0]))
        self.done(j.lists["workers"][0][0])                                # news arrives: the clock restarts from it
        j.poll()
        self.assertEqual(j.gone_workers(), set())
        self.assertIsNone(j.peek_gone())

    def test_a_replacement_is_debited_first_and_only_once(self):
        self.job.start()
        name = f"vtour-w-{JID}-0"
        self.run.instances.pop(name)
        self.job.poll()
        made = self.job.replace_dead()
        self.assertEqual(made, [f"vtour-w-{JID}-0r1"])
        self.assertEqual(self.ledger.used(), 2)
        self.assertIn(made[0], self.run.instances)
        self.run.instances.pop(made[0])
        self.job.poll()
        self.assertEqual(self.job.replace_dead(), [])                    # one replacement a worker
        self.assertEqual(self.ledger.used(), 2)

    def test_no_replacement_when_the_allowance_has_no_room_or_the_cap_is_near(self):
        self.job.start()
        self.run.instances.pop(f"vtour-w-{JID}-0")
        self.job.poll()
        self.ledger.debit(self.ledger.left())
        self.assertEqual(self.job.replace_dead(), [])

    def test_at_the_cap_the_workers_are_deleted_and_the_pc_carries_on(self):
        self.job.start()
        self.clock.t += 3600 * 7                                         # seven hours of a $0.44 worker hour
        st = self.job.poll()
        self.assertTrue(st["capped"])
        self.assertEqual(self.run.instances, {})
        self.assertGreaterEqual(st["spentUsd"], 3.0 * 0.95)
        self.assertEqual(self.job.replace_dead(), [])                    # never after the cap
        self.assertIsNotNone(self.job.next_steal())                      # and the PC may take every chunk

    def test_close_deletes_everything_and_twice_is_safe(self):
        self.job.start()
        self.assertTrue(self.run.left_over()["vms"])
        rec = self.job.close()
        self.assertEqual(self.run.left_over(), {"vms": [], "buckets": [], "accounts": [], "grants": []})
        self.assertEqual(rec["state"], "closed")
        self.job.close()

    def test_a_start_that_fails_part_way_cleans_up_what_it_made(self):
        self.run.fail = ["instances create"]
        with self.assertRaises(C.GcloudError):
            self.job.start()
        self.assertEqual(self.run.left_over(), {"vms": [], "buckets": [], "accounts": [], "grants": []})
        self.assertEqual(self.spend.job(JID)["state"], "closed")

    def test_the_spend_is_kept_per_tour(self):
        self.job.start()
        self.clock.t += 3600
        self.job.poll()
        rec = self.spend.job(JID)
        self.assertAlmostEqual(rec["spentUsd"], C.PRICE_FALLBACK * C.OVERHEAD, places=2)
        self.assertEqual((rec["workers"], rec["sessions"], rec["rootRequests"]), (1, 1, 1))
        self.assertEqual(rec["capUsd"], 3.0)


class Sweep(unittest.TestCase):
    def setUp(self):
        self.run, self.clock = FakeRun(), Clock()
        self.g = C.Gcloud(run=self.run)
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.spend = C.SpendLedger(Path(self._t.name) / "s.json", clock=self.clock)

    def leave(self, job, age_s=0.0):
        """A job that was never cleaned up, made age_s ago."""
        self.run.now = self.clock() - age_s
        email = self.g.sa_email(f"vtour-w-{job}")
        self.g.sa_create(f"vtour-w-{job}", job)
        self.g.bucket_create(f"your-project-id-vtour-{job}", job)
        self.g.project_grant(C.QUOTA_PROJECT, email, "roles/serviceusage.serviceUsageConsumer", datetime.fromtimestamp(self.clock(), timezone.utc), job)
        self.run.instances[f"vtour-w-{job}-0"] = {"name": f"vtour-w-{job}-0", "labels": {"vtour-job": job},
                                                 "creationTimestamp": datetime.fromtimestamp(self.run.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def test_a_named_job_is_found_by_its_label_and_name_and_deleted(self):
        a, b = C.new_job_id(self.clock), "tzzzzzzabcd"
        self.leave(a)
        self.leave(b)
        found = C.cleanup(self.g, job=a, clock=self.clock, log=lambda *_: None, spend=self.spend)
        self.assertEqual(sorted(x.split()[0] for x in found), ["account", "bucket", "vm"])
        left = self.run.left_over()
        self.assertEqual(left["vms"], [f"vtour-w-{b}-0"])
        self.assertEqual(left["accounts"], [self.g.sa_email(f"vtour-w-{b}")])
        self.assertEqual(left["grants"], [self.g.sa_email(f"vtour-w-{b}")])

    def test_older_than_takes_only_the_old_ones_and_dry_run_deletes_nothing(self):
        old, new = C.new_job_id(lambda: self.clock() - 8 * 3600), C.new_job_id(self.clock)
        self.leave(old, age_s=8 * 3600)
        self.leave(new, age_s=60)
        dry = C.cleanup(self.g, older_than_s=6 * 3600, clock=self.clock, dry_run=True, log=lambda *_: None, spend=self.spend)
        self.assertTrue(dry)
        self.assertEqual(len(self.run.instances), 2)
        C.cleanup(self.g, older_than_s=6 * 3600, clock=self.clock, log=lambda *_: None, spend=self.spend)
        self.assertEqual(list(self.run.instances), [f"vtour-w-{new}-0"])
        self.assertEqual(self.run.left_over()["accounts"], [self.g.sa_email(f"vtour-w-{new}")])

    def test_a_grant_whose_account_is_gone_is_found_too(self):
        j = C.new_job_id(lambda: self.clock() - 10 * 3600)
        self.run.members.add(self.g.sa_email(f"vtour-w-{j}"))
        found = C.cleanup(self.g, older_than_s=6 * 3600, clock=self.clock, log=lambda *_: None, spend=self.spend)
        self.assertEqual(found, [f"grant {self.g.sa_email(f'vtour-w-{j}')}"])
        self.assertEqual(self.run.members, set())

    def test_nothing_named_nothing_deleted(self):
        self.leave(C.new_job_id(self.clock))
        self.assertEqual(C.cleanup(self.g, clock=self.clock, log=lambda *_: None, spend=self.spend), [])

    def test_a_swept_job_whose_process_was_killed_gets_its_ledger_record_closed(self):
        j, other = C.new_job_id(lambda: self.clock() - 8 * 3600), C.new_job_id(self.clock)
        for x in (j, other):
            self.spend.start(x, estimate=None, cap_usd=1.0, workers=1)
            self.spend.spent(x, 0.05)
        self.leave(j, age_s=8 * 3600)
        dry = C.cleanup(self.g, older_than_s=6 * 3600, clock=self.clock, dry_run=True, log=lambda *_: None, spend=self.spend)
        self.assertTrue(dry)
        self.assertEqual(self.spend.job(j)["state"], "running")
        C.cleanup(self.g, older_than_s=6 * 3600, clock=self.clock, log=lambda *_: None, spend=self.spend)
        rec = self.spend.job(j)
        self.assertEqual((rec["state"], rec["spentUsd"]), ("closed", 0.05))
        self.assertIn("swept", rec["closeReason"])
        self.assertEqual(self.spend.job(other)["state"], "running")

    def test_job_ids_carry_their_age(self):
        j = C.new_job_id(lambda: 1_800_000_000.0)
        self.assertRegex(j, C.JOB_ID_RE)
        self.assertAlmostEqual(C.job_age_s(j, lambda: 1_800_000_000.0 + 3600), 3600, delta=60)
        self.assertIsNone(C.job_age_s("not-a-job"))


class Quota(unittest.TestCase):
    def test_one_gpu_globally_means_one_worker_whatever_the_regional_quota(self):
        r = FakeRun()
        self.assertEqual(C.Gcloud(run=r).quota()["gpus"], 1)
        r.quotas = {"PREEMPTIBLE_NVIDIA_L4_GPUS": (2, 1), "GPUS_ALL_REGIONS": (4, 0)}
        self.assertEqual(C.Gcloud(run=r).quota()["gpus"], 1)             # one of the regional two is in use
        r.quotas["PREEMPTIBLE_NVIDIA_L4_GPUS"] = (0, 0)
        self.assertEqual(C.Gcloud(run=r).quota()["gpus"], 0)

    def test_the_info_file_is_what_the_review_reads_and_it_goes_stale(self):
        with tempfile.TemporaryDirectory() as t:
            f, clock = Path(t) / "info.json", Clock()
            doc = C.refresh_info(C.Gcloud(run=FakeRun()), f, clock=clock, price_fn=lambda: {"usdPerHour": 0.39, "source": "catalog"})
            self.assertEqual(doc["price"]["usdPerHour"], 0.39)
            self.assertEqual(C.load_info(path=f, clock=clock)["quota"]["gpus"], 1)
            clock.t += 2 * 24 * 3600
            self.assertIsNone(C.load_info(path=f, clock=clock))
            doc = C.refresh_info(C.Gcloud(run=FakeRun()), f, clock=clock, price_fn=lambda: (_ for _ in ()).throw(OSError("offline")))
            self.assertEqual(doc["price"]["usdPerHour"], C.PRICE_FALLBACK)        # the fallback with its source
            self.assertIn("catalog not read", doc["price"]["note"])

    def test_the_catalog_price_adds_the_gpu_and_the_machines_parts(self):
        def sku(desc, price):
            return {"description": desc, "serviceRegions": ["us-east1"],
                    "pricingInfo": [{"pricingExpression": {"tieredRates": [{"unitPrice": {"units": "0", "nanos": int(price * 1e9)}}]}}]}
        skus = [sku("Nvidia L4 GPU attached to Spot Preemptible VMs running in Americas", 0.2), sku("Spot Preemptible G2 Instance Core running in Americas", 0.01),
                sku("Spot Preemptible G2 Instance Ram running in Americas", 0.002), sku("Commitment v1: Nvidia L4 GPU", 9.0), sku("Nvidia L4 GPU running in Americas", 0.56)]
        p = C.catalog_price(lambda: skus)
        self.assertAlmostEqual(p["usdPerHour"], 0.2 + 4 * 0.01 + 16 * 0.002, places=6)
        self.assertIsNone(C.catalog_price(lambda: skus[:2]))


class RelayAndWorker(unittest.TestCase):
    def test_the_relay_bills_the_named_project_never_one_it_guesses_and_renews_a_refused_token(self):
        import io
        import urllib.error
        relay = load("relay")
        toks = iter(["tok1", "tok2"])
        t = relay.Token(fetch=lambda: next(toks))
        seen = []

        class Resp:
            status, headers = 200, {"Content-Type": "application/json"}
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b"{}"

        def opener(req, timeout=0):
            seen.append((req.full_url, req.get_header("Authorization"), req.get_header("X-goog-user-project")))
            if len(seen) == 1:
                raise urllib.error.HTTPError(req.full_url, 401, "x", {}, io.BytesIO(b""))
            return Resp()
        H = relay.make_handler("your-maps-project-id", t, opener)
        out = io.BytesIO()
        h = H.__new__(H)
        h.path, h.wfile = "/v1/3dtiles/root.json?x=1", out
        h.send_response = lambda *a: None
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        h.do_GET()
        self.assertEqual([s[1:] for s in seen], [("Bearer tok1", "your-maps-project-id"), ("Bearer tok2", "your-maps-project-id")])
        self.assertTrue(seen[0][0].startswith("https://tile.googleapis.com/v1/3dtiles/root.json"))
        errors = []
        h2 = H.__new__(H)
        h2.path, h2.wfile = "http://evil.example/v1/3dtiles/x", io.BytesIO()
        h2.send_error = lambda code, *a: errors.append(code)
        h2.do_GET()
        h3 = H.__new__(H)
        h3.path, h3.wfile = "/v1/other", io.BytesIO()
        h3.send_error = lambda code, *a: errors.append(code)
        h3.do_GET()
        self.assertEqual(errors, [404, 404])

    def test_the_relay_refuses_to_start_without_a_project(self):
        relay = load("relay")
        with mock.patch.dict("os.environ", {"QUOTA_PROJECT": ""}):
            self.assertEqual(relay.main(), 2)

    def worker_env(self, tmp, done=()):
        w = load("worker")
        store = {f"done/{i:04d}.json" for i in done}
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            r = mock.Mock(returncode=0, stderr="", stdout="")
            if cmd[:3] == ["gcloud", "storage", "ls"]:
                r.returncode = 0 if cmd[3].split("/", 3)[3] in store else 1
            elif cmd[:3] == ["gcloud", "storage", "cp"] and cmd[3].startswith("gs://") and "chunk-jobs" in cmd[3]:
                i = int(cmd[3][-9:-5])
                Path(cmd[4]).write_text(json.dumps({"w": 1280, "h": 720, "sse": 8, "views": [{"name": f"{(i - 1) * 900 + k:06d}"} for k in range(3)]}))
            elif cmd[0] == "ffmpeg":
                Path(cmd[-1]).write_bytes(b"MP4" + cmd[cmd.index("-start_number") + 1].encode())
            elif cmd[:3] == ["gcloud", "storage", "cp"] and "done/" in cmd[-1]:
                if "--no-clobber" in cmd and cmd[-1].split("/", 3)[3] in store:
                    return r
                store.add(cmd[-1].split("/", 3)[3])
            return r
        rootd = Path(tmp)
        frames = rootd / "work" / "frames"
        frames.mkdir(parents=True)
        (frames / "capture-log.json").write_text(json.dumps({"credits": {"Google · Landsat": 5, "Google · NOAA": 2}}))

        class Sess:
            ran = []
            def __init__(s, root, fr, spec, env=None): s.t0 = 0.0; Sess.spec = (spec, env)
            def run(s, f): Sess.ran.append(Path(f).name)
            def age_s(s): return 0.0
            def close(s): Sess.closed = True
        return w, run, calls, store, Sess

    def test_the_worker_renders_its_chunks_skips_done_ones_and_makes_each_done_object_last(self):
        with tempfile.TemporaryDirectory() as t:
            w, run, calls, store, Sess = self.worker_env(t, done=[5])
            cfg = {"bucket": "b", "lists": [[3, 5, 8]], "debitedBy": "cloudrender:" + JID, "fps": 30, "crf": 20, "sessionS": 8640}
            n = w.run_worker(cfg, 0, Path(t), bucket=w.Bucket("b", run=run), session_factory=Sess, run=run, log=lambda *_: None)
            self.assertEqual(n, 2)
            self.assertEqual(Sess.ran, ["chunk-0003.job.json", "chunk-0008.job.json"])        # 5 was done
            self.assertEqual(Sess.spec[0], {"w": 1280, "h": 720, "sse": 8})
            self.assertEqual(Sess.spec[1]["JE_PLAYER_URL"], "http://127.0.0.1:4175")
            self.assertTrue(Sess.closed)
            enc = next(c for c in calls if c[0] == "ffmpeg")
            self.assertEqual(enc[enc.index("-start_number") + 1], "1800")
            self.assertIn("-crf", enc)
            self.assertEqual(enc[enc.index("-crf") + 1], "20")
            self.assertIn("libx264", enc)
            order = [c[-1].split("/", 3)[3] for c in calls if c[:3] == ["gcloud", "storage", "cp"] and c[-1].startswith("gs://")]
            self.assertLess(order.index("chunks/0003.mp4"), order.index("done/0003.json"))   # the MP4 whole before its done object
            put_done = next(c for c in calls if c[:3] == ["gcloud", "storage", "cp"] and c[-1].endswith("done/0003.json"))
            self.assertIn("--no-clobber", put_done)
            self.assertEqual(os_environ_debit(), "cloudrender:" + JID)

    def test_the_worker_leaves_when_its_session_window_is_used(self):
        with tempfile.TemporaryDirectory() as t:
            w, run, calls, store, Sess = self.worker_env(t)
            Sess.age_s = lambda s: 99999.0
            cfg = {"bucket": "b", "lists": [[3, 5, 8]], "debitedBy": "cloudrender:" + JID, "sessionS": 8640}
            n = w.run_worker(cfg, 0, Path(t), bucket=w.Bucket("b", run=run), session_factory=Sess, run=run, log=lambda *_: None)
            self.assertEqual(n, 1)                                                           # one chunk, then it leaves

    @mock.patch("engine.cesium_render.has_drawtext", lambda ff: True)  # this form, whatever this computer's ffmpeg can
    def test_the_credit_line_and_the_encode_match_the_pcs(self):
        w = load("worker")
        self.assertEqual(w.best_credit({"Google · A": 1, "Google · B": 3}), "Google · B")
        self.assertEqual(w.best_credit({"Landsat": 2}), "Google · Landsat")
        self.assertEqual(w.best_credit({}), "Google")
        from engine import cesium_render as CR
        mine = w.encode_cmd(Path("f"), Path("o.mp4"), fps=30, start=900, frames=900, credit_file=Path("c.txt"))
        theirs = CR.encode_cmd(Path("f"), Path("o.mp4"), fps=30, credit="Google", crf=20, preset="medium", threads=3, start_number=900, frames=900)
        for flag in ("-c:v", "-preset", "-crf", "-pix_fmt", "-video_track_timescale", "-movflags", "-threads", "-start_number", "-frames:v", "-framerate"):
            self.assertEqual(mine[mine.index(flag) + 1], theirs[theirs.index(flag) + 1], flag)
        self.assertIn("drawbox=x=iw-min(iw-16\\,520)-10:y=ih-30:w=min(iw-16\\,520):h=22:color=black@0.48:t=fill", mine[mine.index("-vf") + 1])


def os_environ_debit():
    import os
    return os.environ.get("JE_TILES_DEBITED_BY")


class DriverAndPage(unittest.TestCase):
    def test_the_driver_honours_a_cloud_job_id_only_in_its_own_shape(self):
        src = (ROOT / "player" / "scripts" / "mesh_capture.mjs").read_text(encoding="utf-8")
        self.assertIn("JE_TILES_DEBITED_BY", src)
        self.assertIn("/^cloudrender:[a-z0-9-]{6,40}$/", src)
        browser = (ROOT / "player" / "scripts" / "browser.mjs").read_text(encoding="utf-8")
        self.assertIn("./browser.mjs", src)
        self.assertIn("/usr/bin/google-chrome", browser)
        self.assertIn("--no-sandbox", browser)

    def test_the_workers_page_takes_its_tiles_from_its_own_origin_with_no_key(self):
        page = (ROOT / "player" / "src" / "google3d.js").read_text(encoding="utf-8")
        self.assertIn("__RELAY_3D__", page)
        self.assertIn("/v1/3dtiles/root.json", page)
        cfg = (ROOT / "player" / "vite.worker.config.js").read_text(encoding="utf-8")
        self.assertIn("__RELAY_3D__: 'true'", cfg)
        self.assertIn("__GOOGLE_3D_KEY__: 'null'", cfg)
        self.assertIn("'/v1/3dtiles/': 'http://127.0.0.1:4190'", cfg)
        self.assertNotIn("loadEnv", cfg)                                  # it never reads .env
        startup = (ROOT / "engine" / "cloudworker" / "startup.sh").read_text(encoding="utf-8")
        self.assertNotIn(".env", startup)

    def test_the_bundle_lists_only_what_a_worker_needs(self):
        names = set(C.bundle_files())
        self.assertFalse(any(".env" in n or "secret" in n or "key" in n.lower() for n in names))
        self.assertTrue(all(Path(p).is_file() for p in C.bundle_files().values()))


class PcOrder(unittest.TestCase):
    """render_csv with a real CloudJob on fakes: the order the PC renders its chunks in."""

    def run_render(self, kill_worker: bool):
        from engine import cesium_render as CR
        from tests.test_cesium_render import write_chase_csv
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        tmp = Path(t.name)
        fake = FakeRun()
        gcs, clock = FakeGcs(), Clock()
        order = []

        def factory(*, chunk_jobs, chunks_dir, n_chunks, on_chunk=None):
            job = C.CloudJob(JID, 1, 3.0, chunk_jobs, chunks_dir, n_chunks=n_chunks, cloud_share=0.4, gcloud=C.Gcloud(run=fake), gcs=gcs,
                             ledger=tiles3d.Ledger(tmp / "t.json", stop=900), spend=C.SpendLedger(tmp / "s.json", clock=clock), clock=clock,
                             log=lambda *_: None, on_chunk=on_chunk, sync_fn=lambda lg: None, workdir=tmp / "cloud")
            job.start()
            if kill_worker:
                fake.instances.clear()
                job.poll()
            return job

        def fake_driver(job, fdir):
            order.append(int(job["views"][0]["name"]) // 5 + 1)
            for v in job["views"]:
                (fdir / f"{v['name']}.jpg").write_bytes(b"jpg")
            return {"credits": {"Google": 1}, "unloaded": []}

        def fake_ffmpeg(cmd):
            Path(cmd[-1]).write_bytes(b"mp4")

        csv_path = write_chase_csv(tmp / "camera-msfs-chase-v2.csv", 50, fps=30)
        got = []

        class Fin:
            def add_chunk(self, i, start, n, mp4): got.append(i)
            failed = None
            def finish(self): return {"upload": None}
        res = CR.render_csv(csv_path, tmp / "out", name="demo", fps=30, chunk_frames=5, chunk_encode=True, driver_fn=fake_driver,
                            ffmpeg_fn=fake_ffmpeg, cloud_factory=factory, finisher_factory=lambda **kw: Fin())
        return order, got, res, fake

    def test_a_live_worker_leaves_the_pc_its_own_list_then_the_highest_leftovers(self):
        order, got, res, fake = self.run_render(kill_worker=False)
        self.assertEqual(order, [1, 2, 4, 6, 7, 9, 10, 8, 5, 3])
        self.assertEqual(got, list(range(1, 11)))                        # the finisher still gets every chunk, in order, once
        self.assertEqual(fake.left_over(), {"vms": [], "buckets": [], "accounts": [], "grants": []})   # closed at the end
        self.assertIn("cloud", res)

    def test_a_gone_worker_is_drained_lowest_first_in_step_with_the_pcs_own_list(self):
        order, got, res, fake = self.run_render(kill_worker=True)
        self.assertEqual(order, list(range(1, 11)))                      # ascending: the finisher never waits for a missing chunk
        self.assertEqual(got, list(range(1, 11)))


class Wiring(unittest.TestCase):
    INFO = {"quota": {"gpus": 1}, "price": {"usdPerHour": 0.4, "source": "test"}}

    def chunk_jobs(self, n=10, views=900):
        return {i: {"w": 1280, "h": 720, "views": [{"name": f"{(i - 1) * views + k:06d}"} for k in range(views)]} for i in range(1, n + 1)}

    def test_nothing_cloud_without_the_choice_and_an_approval_that_covers_the_cap(self):
        f, why = C.factory_for(None, 5.0, info=self.INFO)
        self.assertEqual((f, why), (None, "not chosen"))
        f, why = C.factory_for({"workers": 1, "capUsd": 3.0}, 2.99, info=self.INFO)
        self.assertIsNone(f)
        self.assertIn("does not cover the cap", why)
        with mock.patch.object(C, "load_info", return_value=None):
            self.assertIsNone(C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info=None)[0])
        with mock.patch.dict("os.environ", {"JE_CLOUD_RENDER": "0"}):
            self.assertIsNone(C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info=self.INFO)[0])
        f, why = C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info={"quota": {"gpus": 0}})
        self.assertEqual(why, "no GPU quota")
        f, why = C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info=self.INFO)
        self.assertTrue(callable(f))

    def test_the_factory_caps_workers_at_the_quota_and_starts_the_job_it_made(self):
        made = []

        class Fake:
            def __init__(s, job_id, workers, cap, chunk_jobs, chunks_dir, **kw):
                made.append((job_id, workers, cap, kw))
                s.n = kw["n_chunks"]
            def start(s): made.append("started")
            def cloud_chunks(s): return [3, 5]
        f, _ = C.factory_for({"workers": 4, "capUsd": 3.0}, 3.0, info=self.INFO, make=Fake, log=lambda *_: None)
        job = f(chunk_jobs=self.chunk_jobs(300), chunks_dir=Path("x"), n_chunks=300, on_chunk=None)
        self.assertIsInstance(job, Fake)
        self.assertEqual(made[0][1], 1)                                   # four asked, one GPU
        self.assertRegex(made[0][0], C.JOB_ID_RE)
        self.assertEqual(made[1], "started")
        self.assertGreater(made[0][3]["cloud_share"], 0.3)

    def test_a_refused_or_failed_start_means_the_pc_alone(self):
        class Refuse:
            def __init__(s, *a, **k): pass
            def start(s): raise C.CloudRefused("no room")
        class Boom(Refuse):
            def start(s): raise OSError("gcloud missing")
        for cls in (Refuse, Boom):
            f, _ = C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info=self.INFO, make=cls, log=lambda *_: None)
            self.assertIsNone(f(chunk_jobs=self.chunk_jobs(300), chunks_dir=Path("x"), n_chunks=300))
        f, _ = C.factory_for({"workers": 1, "capUsd": 3.0}, 3.0, info=self.INFO, make=Refuse, log=lambda *_: None)
        self.assertIsNone(f(chunk_jobs=self.chunk_jobs(2, 500), chunks_dir=Path("x"), n_chunks=2))   # a film too short to gain

    def test_the_ordered_feed_gives_the_finisher_chunks_in_order_once(self):
        from engine.cesium_render import OrderedFeed
        got = []
        spans = {1: (0, 900), 2: (900, 900), 3: (1800, 450)}
        feed = OrderedFeed(lambda i, start, n, mp4: got.append((i, start, n, Path(mp4).name)), spans)
        feed.offer(3, Path("c3"))
        feed.offer(2, Path("c2"))
        self.assertEqual(got, [])
        feed.offer(1, Path("c1"))
        feed.offer(1, Path("c1"))
        feed.offer(2, Path("c2"))
        self.assertEqual(got, [(1, 0, 900, "c1"), (2, 900, 900, "c2"), (3, 1800, 450, "c3")])

    def test_tourd_records_the_choice_and_its_approval(self):
        from engine import tourd
        base = {"from": {"text": "a", "lat": 1, "lon": 2}, "to": {"text": "b", "lat": 1, "lon": 3}, "mode": "walk"}
        r = tourd.clean({**base, "options": {"streetview": "stops", "accelerate": {"workers": 1, "capUsd": 4.1}}, "approvals": {"accelerateUsd": 4.1}})
        self.assertEqual(r["options"]["accelerate"], {"workers": 1, "capUsd": 4.1})
        self.assertEqual(r["approvals"]["accelerateUsd"], 4.1)
        self.assertNotIn("accelerate", tourd.clean({**base, "options": {"streetview": "stops"}})["options"])
        for bad in ({"workers": 0, "capUsd": 1}, {"workers": 1}, {"workers": 1, "capUsd": 500}, {"workers": True, "capUsd": 1}, "yes"):
            with self.assertRaises(tourd.BadRequest):
                tourd.clean({**base, "options": {"streetview": "stops", "accelerate": bad}})

    def test_the_review_carries_the_accelerate_block_for_a_cesium_film_only(self):
        from engine import tourreview
        info = {"quota": {"gpus": 1}, "price": {"usdPerHour": 0.4, "source": "test"}}
        with mock.patch.dict("os.environ", {"JE_DRONE_BACKEND": "cesium"}), mock.patch.object(C, "load_info", return_value=info):
            r = tourreview.review(20000.0, 5, "ride", used=0, stop_at=900)
        acc = r["drone"]["accelerate"]
        self.assertEqual(acc["local"]["finishMin"], round(r["drone"]["frames"] * C.R_PC / 60.0, 1))
        self.assertIn("options", acc)
        self.assertIn("rootRequests", acc)


if __name__ == "__main__":
    unittest.main()
