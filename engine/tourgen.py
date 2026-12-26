"""Render orchestration behind the web app's "generate a tour" (docs/VTOUR-GENERATE.md): the stages after the
route, from Street View to the library.

    python -m engine.tourgen <job.json> --status <status.jsonl> [--estimate-only] [--no-spend]
    python -m engine.tourgen --package <package name> --status <status.jsonl> [<job.json>] [--no-spend] [--no-drone]

The job file is the tourRequests document as JSON plus `id`, and from tourd (the runner): `slug`, `railPath`
(the Rail it wrote for the chosen stops), `narration` (one wav path per stop) and `workDir` (data/tourd/<id>/).
tourd may rewrite it while tourgen runs: tourgen reads it again at every stage boundary for `approvals` and
`cancel`. The Rail is copied to rails/<slug>.json for the capture (refused if a different Rail is there); the
narration wavs are used as they are; intermediates go under <workDir>/tourgen/ (else data/tourgen/<id>/).
--package runs from a package already captured instead (its Rail is in the package; the job is optional).

Stages, in order (STAGES); one JSON line per change is appended to the status file:
{"key", "state", "detail", "progress"?, "at"}, state one of pending, running, done, blocked, skipped, error.
Two more keys: {"key": "estimate", "estimate": {panos, streetViewLoads, loadsLeftThisMonth, clips, clipsUsd,
droneUsd, minutes, notes[]}} (plus minutesByStage), and the finished tour {"key": "result", "slug", "title"}.

    streetview  the package capture (engine/package.py), only while the month stays under budget.STOP_AT
                Dynamic Street View loads; otherwise blocked and the run stops there (nothing to package).
    clips       gate 19's first+last-frame Wan clips (engine/tourclips.py), only when approvals.clipsUsd covers
                the estimate (and never with --no-spend); otherwise blocked with the amount and the run goes on
                without clips.
    drone       blocked "queued for the manager". Only once approvals.droneUsd covers the flight does it write
                the chase path (render --export msfs-chase --chase-version 2, then --export msfs-bridge: an
                Overpass building query and an Overture read, so never without an approved flight). Done once
                the manager has put the film in the journey folder and written tour-drone.json there
                ({film, csv, hfovDeg}).
    package     engine/webexport.py (without clips or a drone film when those stages are not done), plus a
                640x360 library thumbnail (thumb.jpg), under data/locks/cpu.lock (engine/locks.py cpu()). With a
                drone film, webexport also cuts drone/seg/ (fMP4 segments for MSE, engine/fmp4seg.py) and lists
                them as manifest drone.segments; without one, nothing changes.
    upload      engine/webupload.py to Storage tours/<slug>/.
    library     the tours/<slug> Firestore document (REST, with the gcloud login's token).

Resumable: state lives in data/tourgen/<id>/state.json; a rerun skips done and skipped stages and retries
blocked ones (approvals may have arrived). Clips or a drone film that arrive after the tour was packaged set
package, upload and library back to pending, so the library gets the better tour. Exit 0 when the run has
gone as far as approvals allow (a blocked paid stage is not a failure), 1 on an error, 2 on bad arguments.

Request text is data: ids and slugs pass through slugify() before any path, nothing goes through a shell.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
DATA = SHARED / "data"
WORK = DATA / "tourgen"
RAILS = ROOT / "rails"  # where engine/package.py reads a Rail (this checkout)
VERSION = "tourgen/1"
STAGES = [("streetview", "Street View panoramas"), ("clips", "Generated in-betweens"), ("drone", "Drone's-eye film"),
          ("package", "Web package"), ("upload", "Upload"), ("library", "Library")]
KEYS = [k for k, _ in STAGES]
STATES = {"pending", "running", "done", "blocked", "skipped", "error"}
CLIP_USD = 0.05        # engine/wan_fast_replicate.USD_PER_VIDEO (480p, as billed in gate 19)
DRONE_USD = 1.0        # flat: the manager flies the chase path on AirGPU
DRONE_FILE = "tour-drone.json"
DRONE_WAIT = "waiting for the drone film"  # package, upload and library of a tour that needs its film
FIREBASE_PROJECT = "your-project-id"
BUCKET = "your-project-id.firebasestorage.app"
# Measured rates (minutes in the estimate)
RATES = {
    "capturePanoS": 10.5,   # Street View capture wall time per pano: 9.4-12.3 s over five runs (capture logs, Oct 2026)
    "clipWallS": 10.0,      # gate 19: 114 clips in 19 min, 4 in flight (predict 24.4 s median each)
    "clipColourS": 1.5,     # colour match per clip (81 PNGs)
    "exportPanoS": 1.6,     # webexport per pano: Fell's Point 2026-11-12, 107 panos in 170 s on a loaded PC (an upper bound)
    "exportClipS": 6.0,     # webexport per clip (two H.264 encodes of 81 frames)
    "uploadMBps": 1.0,      # webupload: Fell's Point 2026-11-12, 114 objects, 118 MB in 116 s
    "droneMin": 45.0,       # chase path export plus the manager's AirGPU flight: hands-on, a rough guide
}


class Blocked(Exception):
    """A stage cannot go on without something it does not have (budget, approval, the manager). need_usd: for a
    paid stage blocked for approval, the amount the approval must cover (status line field needUsd)."""

    def __init__(self, why: str, need_usd: float | None = None):
        super().__init__(why)
        self.need_usd = need_usd


def slugify(text: str, max_len: int = 80) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s[:max_len].strip("-") or "x"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Status:
    """The status file: one JSON line per stage change."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, key: str, state: str, detail: str = "", progress: float | None = None, **extra) -> dict:
        if state not in STATES:
            raise ValueError(state)
        rec = {"key": key, "state": state, "detail": detail}
        if progress is not None:
            rec["progress"] = round(float(progress), 3)
        rec.update(extra)
        rec["at"] = now()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[tourgen] {key} {state}: {detail}", file=sys.stderr, flush=True)
        return rec


# --- progress while a stage runs ----------------------------------------------------------------------------------

PROGRESS_N = 5       # a running stage reports every PROGRESS_N items ...
PROGRESS_S = 20.0    # ... or every PROGRESS_S seconds, whichever comes first
POLL_S = 1.0         # how often a quiet subprocess is checked on
CAPTURE_LINE = re.compile(r"^(\d+)/(\d+) (\S+) (\S+)")          # sv_capture.mjs: "37/149 <panoId> OK 5330 ms"
UPLOAD_LINE = re.compile(r"^\[webupload\] progress (\d+)/(\d+)")   # webupload --progress


class Ticker:
    """Throttled {"key", "state": "running", "detail", "progress"} lines for a stage that is under way."""

    def __init__(self, status: Status, key: str, what: str):
        self.status, self.key, self.what = status, key, what
        self.done = self.total = 0
        self.detail = None
        self.last_n, self.last_t = None, time.monotonic()

    def update(self, done: int, total: int, detail: str | None = None) -> None:
        self.done, self.total = done, total
        self.detail = detail or f"{self.what} {done} of {total}"
        if self.last_n is None or done - self.last_n >= PROGRESS_N or time.monotonic() - self.last_t >= PROGRESS_S                 or (done == total and self.last_n != done):  # the last item always gets its line
            self.emit()

    def tick(self) -> None:
        """Called while nothing new has happened: a line every PROGRESS_S seconds keeps the stage alive."""
        if self.total and time.monotonic() - self.last_t >= PROGRESS_S:
            self.emit()

    def emit(self) -> None:
        self.status.emit(self.key, "running", self.detail, self.done / self.total if self.total else 0.0)
        self.last_n, self.last_t = self.done, time.monotonic()


def stream(cmd: list[str], on_line, on_idle=None, cwd: Path = ROOT, env: dict | None = None, echo=None,
           poll_s: float | None = None, timeout_s: float | None = None) -> tuple[int, list[str]]:
    """Run cmd, handing each output line (stdout and stderr) to on_line as it comes and echoing it to echo
    (default this process's stdout, so tourd's log keeps the lines), and calling on_idle about every poll_s
    seconds. Returns (exit code, the last 20 lines)."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", bufsize=1)
    q: queue.Queue = queue.Queue()

    def pump():
        for line in p.stdout:
            q.put(line)
        q.put(None)
    threading.Thread(target=pump, daemon=True).start()
    out = echo or sys.stdout
    poll_s = poll_s or POLL_S
    tail: collections.deque = collections.deque(maxlen=20)
    t0 = time.monotonic()
    while True:
        try:
            line = q.get(timeout=poll_s)
        except queue.Empty:
            line = ""
        if line is None:
            break
        if line:
            out.write(line)
            out.flush()
            tail.append(line.rstrip())
            on_line(line.rstrip("\r\n"))
        if on_idle:
            on_idle()
        if timeout_s and time.monotonic() - t0 > timeout_s:
            p.kill()
            raise RuntimeError(f"{' '.join(cmd[:4])} timed out after {timeout_s:.0f} s")
    rc = p.wait()
    p.stdout.close()
    return rc, list(tail)


# --- estimate --------------------------------------------------------------------------------------------------

def estimate_from(pano_s: list[float], to_capture: int, month_loads: int, stop_at: int, approvals: dict | None = None,
                  have_clips: int = 0) -> dict:
    """The contract's estimate {panos, streetViewLoads, loadsLeftThisMonth, clips, clipsUsd, droneUsd, minutes,
    notes}, plus minutesByStage. Pure arithmetic, no I/O."""
    from .tourclips import clip_steps
    clips = len(clip_steps(pano_s))
    todo = max(0, clips - have_clips)
    clips_usd = round(todo * CLIP_USD, 2)
    left = max(0, stop_at - month_loads)
    n = len(pano_s)
    mb = n * 1.1 + clips * 0.5  # web package size: panos ~1.1 MB, a clip pair ~0.5 MB (Mount Vernon)
    by = {"streetview": round(to_capture * RATES["capturePanoS"] / 60, 1),
          "clips": round(todo * (RATES["clipWallS"] + RATES["clipColourS"]) / 60, 1),
          "drone": RATES["droneMin"],
          "package": round((n * RATES["exportPanoS"] + clips * RATES["exportClipS"]) / 60, 1),
          "upload": round(mb / RATES["uploadMBps"] / 60, 1),
          "library": 0.1}
    notes = [f"{n} distinct panoramas, {to_capture} still to capture ({to_capture} Dynamic Street View loads; "
             f"{month_loads} used this month, the capture stops at {stop_at})",
             f"{clips} steps get a generated in-between at ${CLIP_USD:.2f} each (steps under 2.5 m cross-fade)"
             + (f"; {have_clips} already made" if have_clips else ""),
             f"drone: a flat ${DRONE_USD:.2f}; the manager flies the chase path on AirGPU (hands-on, not automatic)"]
    if to_capture > left:
        notes.append(f"the capture needs {to_capture} loads but only {left} are left under the monthly stop: "
                     "the streetview stage will be blocked")
    ap = approvals or {}
    if clips_usd and float(ap.get("clipsUsd") or 0) + 1e-9 < clips_usd:
        notes.append(f"clips wait for approval of ${clips_usd:.2f}; without it the tour cross-fades the panoramas")
    return {"panos": n, "streetViewLoads": to_capture, "loadsLeftThisMonth": left, "clips": todo, "clipsUsd": clips_usd,
            "droneUsd": DRONE_USD, "minutes": round(sum(v for k, v in by.items() if k != "drone"), 1),
            "minutesByStage": by, "notes": notes}


def clips_gate(estimate_usd: float, approvals: dict | None, no_spend: bool = False,
               spent_usd: float = 0.0) -> tuple[bool, str]:
    """(run, why): clips run only when what is left of the approval (approvals.clipsUsd, a total for the
    request, less spent_usd already on this request's ledger) covers the whole estimate of the clips to go."""
    if estimate_usd <= 0:
        return False, "no step needs a clip"
    if no_spend:
        return False, f"--no-spend: ${estimate_usd:.2f} of clips not run"
    got = float((approvals or {}).get("clipsUsd") or 0)
    left = round(got - spent_usd, 2)
    spent = f" (${spent_usd:.2f} of it spent)" if spent_usd else ""
    if left + 1e-9 < estimate_usd:
        if got > 0:
            return False, (f"approved ${got:.2f}{spent}, ${max(left, 0):.2f} left for ${estimate_usd:.2f} of clips: "
                           f"needs ${estimate_usd - max(left, 0):.2f} more; going on without them")
        return False, f"needs approval of ${estimate_usd:.2f}; going on without clips"
    return True, f"approved ${got:.2f}{spent} for ${estimate_usd:.2f} more"


# --- the run ---------------------------------------------------------------------------------------------------

def work_dir(given: str | None, run_id: str) -> Path:
    """<workDir>/tourgen when the job's workDir is inside the data folder, else data/tourgen/<id>."""
    if given:
        p = Path(given).resolve()
        if p == DATA.resolve() or DATA.resolve() in p.parents:
            return p / "tourgen"
    return WORK / run_id


def narration_wavs(narration) -> list[str] | None:
    """The job's narration as one wav path per stop. tourd writes its own records ({stopId, text, wav, seconds});
    the spec says a list of paths: both are read (the first real Go failed at package on Path(dict))."""
    wavs = [(n.get("wav") if isinstance(n, dict) else n) or "" for n in narration or []]
    return wavs or None


def place_rail(rail_path: Path, slug: str, rails: Path | None = None) -> Path:
    """Copy tourd's Rail to rails/<slug>.json, where the capture reads it. A different Rail already there is
    another tour's: refused, never overwritten."""
    rails = rails or RAILS
    src = json.loads(Path(rail_path).read_text(encoding="utf-8"))
    if slugify(src.get("slug", ""), 200) != slug:
        raise RuntimeError(f"the Rail at {rail_path} is for {src.get('slug')!r}, not {slug!r}")
    dst = rails / f"{slug}.json"
    if dst.exists():
        # A Go pressed again after an error rewrites the same Rail with a new createdAt: that is the same Rail,
        # and the one already there (the one the capture and the package were made from) is kept.
        same = lambda r: {k: v for k, v in r.items() if k != "createdAt"}  # noqa: E731
        if same(json.loads(dst.read_text(encoding="utf-8"))) != same(src):
            raise RuntimeError(f"rails/{slug}.json already holds a different Rail; tourd must pick another slug")
        return dst
    rails.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(src, ensure_ascii=False), encoding="utf-8")
    tmp.replace(dst)
    return dst


class Tour:
    """One tourgen run. The I/O of each stage is a method, so tests can replace them."""

    def __init__(self, job_path: Path | None, status: Status, package: str | None = None, no_spend: bool = False,
                 no_drone: bool = False):
        self.job_path = Path(job_path) if job_path else None
        self.status = status
        self.no_spend = no_spend
        self.no_drone = no_drone
        job = self.read_job()
        self.rail_path = None
        if package:
            self.package = slugify(package, 200)
            self.rail_slug = None
        else:
            rs = job.get("slug") or job.get("railSlug")
            if not rs:
                raise SystemExit("the job has no slug: tourd writes slug and railPath (or use --package)")
            self.rail_slug = slugify(rs, 200)
            self.package = f"{self.rail_slug}-streetview"
            if job.get("railPath"):
                self.rail_path = Path(job["railPath"])
        self.id = slugify(job.get("id") or f"pkg-{self.package}", 120)
        self.dir = work_dir(job.get("workDir"), self.id)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_f = self.dir / "state.json"
        from .wan_fast_replicate import read_json
        self.state = read_json(self.state_f, None) or {"id": self.id, "package": self.package, "stages": {}}

    # job and state
    def read_job(self) -> dict:
        if not self.job_path:
            return {}
        j = json.loads(self.job_path.read_text(encoding="utf-8"))
        if not isinstance(j, dict):
            raise SystemExit("the job file is not a JSON object")
        return j

    def save(self) -> None:
        from .wan_fast_replicate import write_json  # atomic: a per-process temp name, Windows replace retries
        write_json(self.state_f, self.state)

    def mark(self, key: str, state: str, detail: str = "", progress: float | None = None, **extra) -> None:
        self.state["stages"][key] = {"state": state, "detail": detail, "at": now(), **extra}
        self.save()
        self.status.emit(key, state, detail, progress, **extra)

    def stage_state(self, key: str) -> str | None:
        return (self.state["stages"].get(key) or {}).get("state")

    # paths
    @property
    def pdir(self) -> Path:
        return DATA / "packages" / self.package

    @property
    def clips_root(self) -> Path:
        return self.dir / "clips"

    def pkg(self) -> dict:
        return json.loads((self.pdir / "package.json").read_text(encoding="utf-8"))

    def slug(self) -> str:
        s = self.pkg()["rail"]["slug"]
        if s != slugify(s, 200):
            raise SystemExit(f"package slug {s!r} is not a plain slug")
        return s

    # I/O hooks (replaced in tests)
    def month_loads(self) -> tuple[int, int]:
        from .budget import STOP_AT, month_to_date
        return month_to_date()["loads"], STOP_AT

    def dry_run(self) -> tuple[list[float], int]:
        """(pano s along the route, panos still to capture)."""
        if self.pdir.joinpath("package.json").exists() and (self.rail_slug is None or self.stage_state("streetview") == "done"):
            return [p["s"] for p in self.pkg()["panos"]], 0
        from .package import build
        if self.rail_path:
            place_rail(self.rail_path, self.rail_slug)
        dry = build(self.rail_slug, provider="streetview", dry_run=True, spacing_m=self.spacing(),
                    stops_only=self.drone_led())
        return [p["firstS"] for p in dry["panos"]], len(dry["vsPackage"]["needCapture"])

    # options (docs/VTOUR-GENERATE.md, "review"): {streetview: "full" | "sparse" | "stops", clips, drone}; none = a full tour
    def options(self) -> dict:
        from .tourreview import options_of
        return options_of(self.read_job())

    def drone_led(self) -> bool:
        """A drone-led tour (options.streetview "stops"): Street View at the stops, Mapillary between, the drone
        film carries the ride; no clips, the drone required (engine/package.py stops_select, mapillary_fill)."""
        return self.options()["streetview"] == "stops"

    def drone_required(self) -> bool:
        """A tour that must not finish without its drone film: a drone-led one (options.streetview "stops"), or one the
        runner marked droneRequired at the Go (engine/tourd.py)."""
        return self.drone_led() or bool(self.read_job().get("droneRequired"))

    def spacing(self) -> float | None:
        """A sparse tour's pano spacing: the review's own (what the user saw), else worked out the same way now."""
        if self.options()["streetview"] != "sparse":
            return None
        from . import tourreview as TR
        job = self.read_job()
        opt = TR.option(job.get("review"), "sparse")
        if opt and opt.get("spacingM"):
            return float(opt["spacingM"])
        rail = json.loads(Path(self.rail_path).read_text(encoding="utf-8")) if self.rail_path else self.pkg()["rail"]
        used, stop_at = self.month_loads()
        return TR.sparse_spacing(rail["samples"][-1]["s"], len(rail.get("stops") or []), max(0, stop_at - used))

    def drone_usd(self) -> float:
        """What a drone flight needs approved: $0 under JE_DRONE_BACKEND=cesium (local render), else the review's
        figure when the request has one (worked out again when the Go's droneCruiseMps differs from the speed the
        review used), else the flat DRONE_USD."""
        from . import cesium_render
        if cesium_render.drone_backend() == "cesium":
            return 0.0
        d = (self.read_job().get("review") or {}).get("drone") or {}
        if not isinstance(d.get("usd"), (int, float)):
            return DRONE_USD
        ck = self.drone_clock()
        if isinstance(d.get("cruiseMps"), (int, float)) and abs(float(d["cruiseMps"]) - ck["cruiseMps"]) > 1e-6:
            for c in d.get("cruiseChoices") or []:  # the figure the review screen showed for the speed chosen
                if isinstance(c, dict) and isinstance(c.get("usd"), (int, float)) \
                        and abs(float(c.get("cruiseMps") or 0) - ck["cruiseMps"]) < 1e-6:
                    return float(c["usd"])
            from .tourreview import drone_estimate, excursions_of, spurs_of
            rail = json.loads(Path(self.rail_path).read_text(encoding="utf-8")) if self.rail_path else self.pkg()["rail"]
            exc_s, n_exc = excursions_of(rail.get("stops"))
            return float(drone_estimate(rail["samples"][-1]["s"], len(rail.get("stops") or []), ck["mode"],
                                        ck["cruiseMps"], *spurs_of(rail), exc_s=exc_s, n_exc=n_exc)["usd"])
        return float(d["usd"])

    def drone_clock(self) -> dict:
        """The drone film's clock (engine/timeline.drone_clock): the request's mode (walk, ride) and its
        options.droneCruiseMps, else the tour's own pace (tourreview.pace_for: walking pace while the flight stays
        within 45 min, else the pace that makes it 45, at most 10 m/s; 2026-11-21)."""
        from .timeline import drone_clock
        job = self.read_job()
        mode = job.get("mode") or (job.get("request") or {}).get("mode")
        if not mode:
            try:
                mode = (self.pkg()["rail"].get("router") or {}).get("profile")
            except (OSError, KeyError, ValueError):
                mode = None
        cruise, fps = self.options().get("droneCruiseMps"), None
        if not isinstance(cruise, (int, float)) or isinstance(cruise, bool):
            cruise, fps = self.tour_pace(mode)
        ck = drone_clock(mode, cruise, fps)
        if cruise is not None and self.options().get("droneCruiseMps") is None:
            ck["from"] = ("the tour's length (walkable within 4 h: walking pace at 60 fps)" if fps else
                          "the tour's length (about 45 min of flight, 3-10 m/s)")
        return ck

    def tour_pace(self, mode) -> tuple[float | None, int | None]:
        """(cruise, fps): tourreview.pace_for on this tour's Rail (its length, stops and foot spurs), and 60 fps when the
        route is walkable (tourreview.walkable), else None (the mode's); (None, None) without a Rail yet."""
        from .tourreview import WALK_FLIGHT_FPS, pace_for, spurs_of, walkable
        try:
            rail = json.loads(Path(self.rail_path).read_text(encoding="utf-8")) if self.rail_path else self.pkg()["rail"]
        except (OSError, KeyError, ValueError, TypeError):
            return None, None
        length = float(rail["samples"][-1]["s"])
        return (pace_for(length, len(rail.get("stops") or []), *spurs_of(rail), mode="ride" if mode == "ride" else "walk"),
                WALK_FLIGHT_FPS if walkable(length) else None)

    def capture(self) -> None:
        from .journey import ensure_player

        class _R:
            def log(self, *a, **k):
                pass
        if self.rail_path:
            place_rail(self.rail_path, self.rail_slug)
        ensure_player(_R())
        # In a subprocess, read as it runs: sv_capture.mjs prints "n/N <panoId> OK <ms>" per pano, and the
        # stage reports "captured n of N" every PROGRESS_N panos or PROGRESS_S seconds (then the stitching).
        t = Ticker(self.status, "streetview", "captured")

        def line(text: str) -> None:
            m = CAPTURE_LINE.match(text)
            if m:
                n, total = int(m[1]), int(m[2])
                t.update(n, total, f"captured {n} of {total}" + (", stitching" if n == total else ""))
        rc, tail = stream(self.capture_cmd(), line, t.tick, env={**os.environ, "PYTHONUNBUFFERED": "1"})
        if rc == 3:  # engine.package --pools: some panos wait for a pool to reopen (tiles daily, or next month)
            msg = next((ln for ln in reversed(tail) if "pools:" in ln), "panos left for the pools to reopen")
            raise Blocked(f"{msg.split('pools:', 1)[-1].strip()} (tiles reopen tomorrow, the others next month)")
        if rc:
            raise RuntimeError(f"the capture failed (exit {rc}): {' | '.join(tail[-3:])}")

    def pool_plan(self, n: int, used: int, stop_at: int) -> tuple[list[dict], int]:
        """How n new panos would be shared across the free pools this month (engine/svpools.py)."""
        from . import svpools as SP
        return SP.plan(n, SP.allowance(used, stop_at))

    def capture_cmd(self) -> list[str]:
        sp = self.spacing()
        return [sys.executable, "-u", "-m", "engine", "package", self.rail_slug, "--provider", "streetview",
                "--pools"] + (["--spacing", f"{sp:g}"] if sp else []) + (["--stops"] if self.drone_led() else [])

    def run_clips(self, budget: float) -> dict:
        from . import tourclips
        from .locks import cpu
        with cpu(f"tourgen {self.id}", "clip anchors"):
            tourclips.build(self.pdir, self.clips_root)
        # Cancel: the runner writes cancel into the job file before it stops this process; between predictions
        # the clip runner reads it and creates no further one.
        return tourclips.run(self.clips_root, budget, cancelled=lambda: bool(self.read_job().get("cancel")))

    def have_clips(self) -> int:
        from . import tourclips
        return sum(1 for k in tourclips.keys(self.clips_root) if tourclips.matched(self.clips_root, k))

    def chase_path(self) -> str:
        jdir = DATA / "journeys" / self.slug()
        if (jdir / "camera-msfs-chase-v2.bridge.json").exists() and (jdir / "chase-v2-report.json").exists() \
                and self.clock_matches(jdir):
            return "camera-msfs-chase-v2.bridge.json"
        from .locks import cpu
        log = self.dir / "drone-export.log"
        with cpu(f"tourgen {self.id}", "chase path export"):
            self._chase_export(log, jdir)
        return "camera-msfs-chase-v2.bridge.json"

    def clock_matches(self, jdir: Path) -> bool:
        """Whether the journey's base drone clock (camera-msfs.json) is this request's (drone_clock): its cruise,
        acceleration and fps, and the rule it was built by (camera.timeline: the route's clock for a drone-led tour,
        the panoramas' otherwise; TIMELINE_RULE_VERSION). One made on another clock or by an older rule (a Walk export
        before Ride's, a changed droneCruiseMps, a drone-led tour's gap-hopping export before 2026-11-18) is made
        again, and the chases built on it with it."""
        f = jdir / "camera-msfs.json"
        if not f.exists():
            return False
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        ck, cam = self.drone_clock(), doc.get("camera") or {}
        from .timeline import ACCEL, TIMELINE_RULE_VERSION
        rule = cam.get("timeline") or {}  # absent before 2026-11-18: made by the old rule, so made again
        return (abs(float(cam.get("cruiseMps") or 0) - ck["cruiseMps"]) < 1e-6
                and abs(float(cam.get("accelMps2") or ACCEL) - ck["accelMps2"]) < 1e-3
                and int((doc.get("clock") or {}).get("fps") or 0) == ck["fps"]
                and rule.get("version") == TIMELINE_RULE_VERSION
                and rule.get("rule") == ("route" if self.drone_led() else "panoramas"))

    def chase_steps(self, jdir: Path) -> list[list[str]]:
        """The exports the chase path needs. chase-v2 builds on the journey's base drone clock
        (camera-msfs.json, `render --export msfs`), which a tour made by the generator does not have yet
        (request DYcMPaPmss5JMBrux9DA, Nov 17, 2026), so that comes first when it is missing or on another clock
        (clock_matches: the mode's cruise, acceleration and fps, engine/timeline.drone_clock), then the v1 chase
        (camera-msfs-chase.json), which chase-v2 reads for its before-and-after report."""
        ck = self.drone_clock()
        fresh = not self.clock_matches(jdir)
        steps = [["--export", "msfs", "--cruise", f"{ck['cruiseMps']:g}", "--accel", f"{ck['accelMps2']:g}",
                  "--fps", str(ck["fps"]), "--no-audio"]] if fresh else []
        if fresh or not (jdir / "camera-msfs-chase.json").exists():  # chase-v2 compares itself with v1 (its report)
            steps.append(["--export", "msfs-chase"])
        if fresh or not (jdir / "chase-v2-report.json").exists():  # chase-v2 writes its report last
            steps.append(["--export", "msfs-chase", "--chase-version", "2"])
        return steps + [["--export", "msfs-bridge", "--expect-min", f"{self.flight_estimate_min():g}"]]

    def flight_estimate_min(self) -> float:
        """The review's flight estimate for this tour's clock (tourreview.drone_estimate), from its own Rail: the
        bridge export refuses a path under half or over twice it."""
        from .tourreview import drone_estimate, excursions_of, spurs_of
        rail = self.pkg()["rail"]
        ck = self.drone_clock()
        exc_s, n_exc = excursions_of(rail.get("stops"))   # the drone's out-and-back flights to sites off the road
        return float(drone_estimate(float(rail["samples"][-1]["s"]), len(rail.get("stops") or []), ck["mode"],
                                    ck["cruiseMps"], *spurs_of(rail), exc_s=exc_s, n_exc=n_exc)["flightMin"])

    def _chase_export(self, log: Path, jdir: Path) -> None:
        for args in self.chase_steps(jdir):
            with log.open("a", encoding="utf-8") as lf:
                r = subprocess.run([sys.executable, "-m", "engine", "render", self.package, *args], cwd=ROOT,
                                   stdout=lf, stderr=subprocess.STDOUT, timeout=3600)
            if r.returncode:
                raise RuntimeError(f"render {' '.join(args)} failed (exit {r.returncode}); see {log}")

    def drone_film(self) -> dict | None:
        f = DATA / "journeys" / self.slug() / DRONE_FILE
        if not f.exists():
            return None
        d = json.loads(f.read_text(encoding="utf-8"))
        jdir = f.parent
        film_rel = str(d["film"]).replace("\\", "/")
        csv_rel = str(d["csv"]).replace("\\", "/")
        if ".." in Path(film_rel).parts or Path(film_rel).is_absolute():
            film_rel = Path(film_rel).name
        if ".." in Path(csv_rel).parts or Path(csv_rel).is_absolute():
            csv_rel = Path(csv_rel).name
        if not ((jdir / film_rel).exists() and (jdir / csv_rel).exists()):
            return None
        return {"film": film_rel, "csv": csv_rel, "hfovDeg": float(d.get("hfovDeg", 60.0))}

    def export(self, clips: bool, drone: dict | None) -> Path:
        from . import webexport as WE
        from .webexport import PARTS
        gate19 = self.clips_root if clips else None
        kw = {"drone": bool(drone), "narration_wavs": narration_wavs(self.read_job().get("narration"))}
        if drone:
            kw.update(drone_film=drone["film"], drone_csv=drone["csv"], drone_hfov=drone["hfovDeg"])
        from .locks import cpu
        t = Ticker(self.status, "package", "exported")
        words = {"panos": "panoramas exported", "clips": "clips encoded"}
        kw["progress"] = lambda part, k, n: t.update(k, n, f"{words.get(part, part)}: {k} of {n}")
        with cpu(f"tourgen {self.id}", f"webexport {self.package}"):  # encodes and TTS: one heavy CPU job at a time
            self.ensure_minimap()
            out = WE.export(self.package, DATA, gate19, set(PARTS), **kw)
            self.thumb(out)
        return out

    def ensure_minimap(self) -> dict | None:
        """The minimap's data (journeys/<slug>/inlay.json and inlay-context.json) from the Rail when the tour has
        none: a generated tour has no film, which is where the hand-built tours got theirs. webexport then draws
        minimap.png and sets manifest.minimap."""
        from . import inlay as IN
        jdir = DATA / "journeys" / self.slug()
        if (jdir / "inlay.json").exists():
            return None
        pkg = self.pkg()
        return IN.write_from_rail(pkg["rail"], jdir, [[p["lat"], p["lon"]] for p in pkg["panos"]])

    def thumb(self, out: Path) -> None:
        """thumb.jpg: 640x360, the first stop's view (else the first pano's forward view) for the library card."""
        import cv2
        from .tourclips import pano_view
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        # the first stop with a panorama of its own (a stop reached on foot past the road's end has none)
        st = next((s for s in man.get("stops") or [] if s.get("pano") is not None), None)
        i = st["pano"] if st else 0
        p = man["panos"][i]
        heading = st["heading"] if st and st.get("heading") is not None else p["heading"]
        eq = cv2.imread(str(out / p["file"]))
        cv2.imwrite(str(out / "thumb.jpg"), pano_view(eq, p.get("centerHeading", 0.0), heading, 75.0, 640, 360),
                    [cv2.IMWRITE_JPEG_QUALITY, 85])

    def upload(self, slug: str) -> dict:
        from .webupload import package_files
        web = DATA / "web" / slug
        files = package_files(web)  # what the player needs (no progressive drone.mp4 beside its segments)
        log = self.dir / "upload.log"
        t = Ticker(self.status, "upload", "sent")

        def line(text: str) -> None:
            m = UPLOAD_LINE.match(text)
            if m:
                t.update(int(m[1]), int(m[2]), f"{m[1]} of {m[2]} objects")
        for attempt in range(1, 4):  # webupload skips what is already up; a busy PC can time out gcloud's token
            with log.open("a", encoding="utf-8") as lf:
                lf.write(f"--- attempt {attempt} {now()}\n")
                lf.flush()
                rc, _ = stream(self.upload_cmd(slug), line, t.tick, echo=lf, timeout_s=4 * 3600,
                               env={**os.environ, "PYTHONUNBUFFERED": "1"})
            if rc == 0:
                break
            if attempt < 3:
                time.sleep(60)
        if rc:
            raise RuntimeError(f"webupload failed 3 times (exit {rc}); see {log}")
        last = [ln for ln in log.read_text(encoding="utf-8").splitlines() if "done:" in ln][-1:]
        return {"objects": len(files), "bytes": sum(p.stat().st_size for p in files), "log": last[0] if last else "",
                **self.prune_insets(slug, web, log)}

    def prune_insets(self, slug: str, web: Path, log: Path) -> dict:
        """The bucket's older inset versions (engine/insetfiles.py) deleted once the live manifest names this package's
        list, as republish --inset does: a tour packaged again leaves its earlier inset-<v>/ behind otherwise. A
        package without an inset prunes nothing; a failure here is noted, never the upload's (the tour is up)."""
        from . import insetfiles as IF
        cur = IF.current(web)
        if cur is None:
            return {}
        from .republish import prune_remote
        notes = []
        try:
            with log.open("a", encoding="utf-8") as lf:
                def note(m):
                    notes.append(m)
                    lf.write(f"[prune] {m}\n")
                rc = prune_remote(slug, cur.name, IF.parts_of(web, cur.name), log=note)
        except Exception as e:  # noqa: BLE001
            return {"insetPrune": f"older insets not pruned: {type(e).__name__}: {str(e)[:200]}"}
        return {"insetPrune": notes[-1] if notes else ("done" if rc == 0 else "not pruned")}

    def upload_cmd(self, slug: str) -> list[str]:
        return [sys.executable, "-u", "-m", "engine.webupload", slug, "--data", str(DATA), "--progress",
                "--limit-gb", f"{self.upload_limit_gb():g}"]

    def upload_limit_gb(self) -> float:
        """webupload's limit: 2 GB, or, when the review showed the drone film's size and the Go accepted it, that
        film and its speed films plus PACKAGE_REST_GB (panoramas, track, narration) plus 20%: a long ride's segments alone pass 2 GB
        (the 42-minute Kardamyli ride's were 1.5 GB)."""
        from .webupload import LIMIT_GB
        d = (self.read_job().get("review") or {}).get("drone") or {}
        film = d.get("filmGb")
        if isinstance(film, (int, float)):  # and the speed films (2026-11-22); a review from before them: 0.95x the film
            film = float(film) + float(d["speedFilmsGb"] if isinstance(d.get("speedFilmsGb"), (int, float)) else 0.95 * film)
        if not self.options()["drone"] or not isinstance(film, (int, float)):
            return LIMIT_GB
        from .tourreview import PACKAGE_REST_GB
        return round(max(LIMIT_GB, (float(film) + PACKAGE_REST_GB) * 1.2), 2)

    def write_library(self, doc: dict) -> None:
        from .webupload import Gcs
        tok = Gcs(BUCKET).token()
        url = (f"https://firestore.googleapis.com/v1/projects/{FIREBASE_PROJECT}/databases/(default)/documents/tours/"
               f"{urllib.parse.quote(doc['slug'], safe='')}")
        body = json.dumps({"fields": {k: fs_value(v) for k, v in doc.items()}}).encode()
        rq = urllib.request.Request(url, data=body, method="PATCH",
                                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                             "x-goog-user-project": FIREBASE_PROJECT})
        try:
            with urllib.request.urlopen(rq, timeout=60) as r:
                r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Firestore PATCH tours/{doc['slug']}: HTTP {e.code} {e.read()[:300]!r}") from None

    # the stages
    def stage_streetview(self, est: dict) -> str:
        if self.rail_slug is None:
            return f"already captured: package {self.package}, {est['panos']} panos"
        if est["streetViewLoads"] == 0 and self.pdir.joinpath("package.json").exists():
            return f"{est['panos']} panos, all captured"
        used, stop_at = self.month_loads()
        n = est["streetViewLoads"]
        steps, left = self.pool_plan(n, used, stop_at)
        if left:
            raise Blocked(f"{n} panos to capture; Google's three free pools have room for {n - left} this month "
                          f"(dynamic {used} of {stop_at} used, then tiles, then static); waits for next month")
        how = ", ".join(f"{st['panos']} by {st['pool']}" for st in steps)
        self.mark("streetview", "running", f"capturing {n} panos ({how})", 0.0)
        self.capture()
        return f"{len(self.pkg()['panos'])} panos captured"

    def stage_clips(self, est: dict) -> str:
        from .tourclips import clip_steps
        opts = self.options()
        if opts["streetview"] == "stops":
            return "skipped:a drone-led tour has no clips"
        if not opts["clips"]:
            return ("skipped:a sparse tour has no clips (the player cross-fades the panoramas)"
                    if opts["streetview"] == "sparse" else "skipped:not chosen")
        need = len(clip_steps([p["s"] for p in self.pkg()["panos"]]))
        have = self.have_clips()
        if need == 0:
            return "skipped:no step is long enough for a clip"
        if have >= need:
            return f"{have} clips"
        usd = round((need - have) * CLIP_USD, 2)
        spent = self.clips_spent()
        approvals = self.read_job().get("approvals")
        go, why = clips_gate(usd, approvals, self.no_spend, spent)
        if not go:
            # needUsd: the approval is a total for the request, so it must cover what was spent plus the clips to go.
            raise Blocked(why, None if self.no_spend else round(spent + usd, 2))
        self.mark("clips", "running", f"{need - have} clips, {why}", have / need)
        # The runner's cap is the ledger's total: what this request already spent plus the clips to go, and
        # never past the approval.
        cap = round(min(spent + usd, float((approvals or {}).get("clipsUsd") or 0)), 2)
        from .wan_fast_replicate import Busy
        try:
            r = self.run_clips(cap)
        except Busy as e:
            raise Blocked(f"another tourgen is making these clips: {e}") from None
        if r["clips"] == 0:
            raise RuntimeError(f"no clip came back (ledger ${r['usd']:.2f})")
        if r["clips"] < need:
            # Not done: a rerun resumes the missing ones (under the approval), the package uses what there is.
            raise Blocked(f"{r['clips']} of {need} clips (ledger ${r['usd']:.2f}); "
                          f"{need - r['clips']} not made (failed after retries, or the cap); a rerun resumes them")
        return f"{r['clips']} of {need} clips (ledger ${r['usd']:.2f})"

    def clips_spent(self) -> float:
        """What this request's clip ledger has spent so far."""
        from .wan_fast_replicate import read_json
        led = read_json(self.clips_root / "ledger.json", None)
        return float(led["usd"]) if led else 0.0

    def clips_complete(self) -> bool:
        from .tourclips import clip_steps
        return self.have_clips() >= len(clip_steps([p["s"] for p in self.pkg()["panos"]]))

    def _finisher_factory(self, jdir: Path):
        """The finisher_factory both drone renderers take (None: JE_FINISH_DURING_RENDER=0)."""
        if os.environ.get("JE_FINISH_DURING_RENDER", "1") == "0":
            return None
        from . import dronefinish
        return dronefinish.tourgen_factory(
            data=DATA, slug=self.slug(), jdir=jdir, upload=os.environ.get("JE_STREAM_UPLOAD", "1") != "0",
            background=os.environ.get("JE_FINISH_PARALLEL", "1") != "0",
            log=lambda m: self.status.emit("drone", "running", str(m)[:200]))

    def _earthstudio_render(self, jdir: Path, csv_path: Path) -> dict:
        """The drone film from Google Earth Studio's Cloud Render (engine/esrender.py), the fallback while Google 3D Tiles has no
        room (JE_DRONE_FALLBACK=earthstudio). Blocked, not failed, while it waits for his sign-in, the day's 10 minutes of film,
        or Google's queue: the next run goes on from the parts and chunks on disk."""
        from . import cesium_render, esrender
        cfg = cesium_render.env_config()

        def on_progress(done: int, total: int, note: str) -> None:
            self.status.emit("drone", "running", note, min(0.99, done / max(1, total)))

        try:
            res = esrender.render_csv(csv_path, jdir / "earth-studio", name=self.slug(), fps=cfg["fps"], seconds=cfg["maxSeconds"],
                                      chunk_frames=cfg["chunkFrames"], progress=on_progress,
                                      finisher_factory=self._finisher_factory(jdir))
        except esrender.EarthStudioBlocked as e:
            raise Blocked(f"Earth Studio: {e}") from None
        cesium_render.publish_to_journey(res, jdir)
        return res

    def _cesium_render(self, jdir: Path, csv_path: Path) -> dict:
        """Render the chase CSV locally via headless CesiumJS 3D Tiles and publish tour-drone.json."""
        from . import cesium_render
        from .journey import ensure_player

        class _R:
            def log(self, *a, **k):
                pass
        ensure_player(_R())
        cfg = cesium_render.env_config()
        out_dir = jdir / "cesium-3d"

        def on_progress(done: int, total: int, note: str) -> None:
            self.status.emit("drone", "running", note, min(0.99, done / max(1, total)))

        # The delivery film, its segments, the speed films and their upload are made chunk by chunk while later chunks
        # render (engine/dronefinish.py). JE_FINISH_DURING_RENDER=0 turns it off, JE_FINISH_PARALLEL=0 does each chunk's
        # finishing between chunks instead of beside the next one, JE_STREAM_UPLOAD=0 leaves the upload to the upload stage.
        factory = self._finisher_factory(jdir)
        # The per-tour accelerate choice (engine/cloudrender.py): only when the request records it (options.accelerate) and
        # approvals.accelerateUsd covers its cap; otherwise the PC renders alone, free, exactly as before.
        cloud_factory = None
        choice = (self.read_job().get("options") or {}).get("accelerate") if isinstance(self.read_job().get("options"), dict) else None
        if choice:
            from . import cloudrender
            cloud_factory, why = cloudrender.factory_for(
                choice, float((self.read_job().get("approvals") or {}).get("accelerateUsd") or 0),
                log=lambda m: self.status.emit("drone", "running", str(m)[:200]))
            if cloud_factory is None:
                self.status.emit("drone", "running", f"cloud: not used, the PC renders alone ({why})")
        res = cesium_render.render_csv(
            csv_path, out_dir, name=self.slug(), cloud_factory=cloud_factory,
            fps=cfg["fps"], seconds=cfg["maxSeconds"], w=cfg["w"], h=cfg["h"], sse=cfg["sse"], hfov_deg=cfg["hfov"],
            chunk_frames=cfg["chunkFrames"], player_url=cfg["playerUrl"],
            swiftshader=cfg["swiftshader"], progress=on_progress, finisher_factory=factory,
        )
        cesium_render.publish_to_journey(res, jdir)
        return res

    def stage_drone(self, est: dict) -> str:
        if self.no_drone and self.drone_led():
            raise RuntimeError("a drone-led tour needs its drone film, but tourgen was run with --no-drone")
        if self.no_drone:
            return "skipped:--no-drone: no chase path, no film"
        if not self.options()["drone"]:
            return "skipped:not chosen"
        film = self.drone_film()
        if film:
            return f"film {film['film']} ({film['csv']})"
        from . import cesium_render
        if cesium_render.drone_backend() == "cesium":
            self.status.emit("drone", "running", "exporting chase path")
            self.chase_path()
            jdir = DATA / "journeys" / self.slug()
            csv_path = jdir / "camera-msfs-chase-v2.csv"
            from . import esrender
            if esrender.enabled():   # JE_DRONE_FALLBACK=earthstudio: the whole film is one look, chosen here and kept
                from . import esp_export
                rows, src_fps = esp_export.load_rows(csv_path)
                pick = esrender.decide(jdir, max(0.0, (len(rows) - 1) / src_fps))
                if pick["backend"] == "earthstudio":
                    self.status.emit("drone", "running", f"Earth Studio instead of 3D Tiles: {pick['why']}")
                    res = self._earthstudio_render(jdir, csv_path)
                    return f"Earth Studio {res['frames']} frames in {res['parts']} part(s) ({res['renderWallS']:.0f}s this run)"
            res = self._cesium_render(jdir, csv_path)
            return (f"cesium 3D Tiles {res['frames']} frames "
                    f"({res['renderWallS']:.0f}s, {res['msPerFrame']:.0f} ms/f, {res['unloadedFrames']} unloaded)")
        got = float((self.read_job().get("approvals") or {}).get("droneUsd") or 0)
        need = round(self.drone_usd(), 2)
        if got + 1e-9 < need:
            # No flight approved: the chase path (an Overpass building query and an Overture read) waits too.
            raise Blocked(f"needs approval of ${need:.2f}; queued for the manager", need)
        path = self.chase_path()
        raise Blocked(f"chase path written (journeys/{self.slug()}/{path}); queued for the manager")

    def _repackage_if_new(self, key: str) -> None:
        """Clips (more than the package has) or a drone film that arrived after the tour was packaged:
        package, upload and list it again."""
        if key == "clips":
            new = self.have_clips() > int(self.state.get("packagedClips", 0))
        elif key == "drone":
            new = self.stage_state("drone") == "done" and not self.state.get("packagedDrone")
        else:
            return
        if new:
            for k in ("package", "upload", "library"):
                if self.stage_state(k) == "done":
                    self.mark(k, "pending", f"again, with the new {key}")

    def stage_package(self, est: dict) -> str:
        have = self.have_clips()
        clips = have > 0  # every clip made so far, a partial set included (a step without one cross-fades)
        drone = self.drone_film() if self.stage_state("drone") == "done" else None
        out = self.export(clips, drone)
        self.state["packagedClips"] = have
        self.state["packagedDrone"] = bool(drone)
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.state["manifest"] = {k: man.get(k) for k in ("slug", "title", "lengthM", "hasClips", "hasDrone", "bytes")}
        self.state["manifest"]["stops"] = len(man.get("stops") or [])
        return (f"{len(man['panos'])} panos, {sum(1 for s in man['steps'] if s['clip'])} clips, "
                f"{'a' if man['hasDrone'] else 'no'} drone film, {man['bytes'] / 2**20:.0f} MB")

    def stage_upload(self, est: dict) -> str:
        r = self.upload(self.slug())
        self.state["upload"] = r
        return f"{r['objects']} objects, {r['bytes'] / 2**20:.0f} MB in tours/{self.slug()}/"

    def library_doc(self) -> dict:
        m = self.state.get("manifest") or {}
        job = self.read_job()
        title = m.get("title") or self.pkg()["rail"]["title"]
        parts = title.split(" to ", 1)
        frm = (job.get("from") or {}).get("text") or parts[0]
        to = (job.get("to") or {}).get("text") or (parts[1] if len(parts) > 1 else "")
        doc = {"slug": self.slug(), "title": title, "createdAt": now(), "lengthM": round(float(m.get("lengthM") or 0), 1),
               "stops": int(m.get("stops") or 0), "hasClips": bool(m.get("hasClips")), "hasDrone": bool(m.get("hasDrone")),
               "from": frm, "to": to, "thumb": f"tours/{self.slug()}/thumb.jpg"}
        if job.get("id"):
            doc["requestId"] = str(job["id"])
        return doc

    def stage_library(self, est: dict) -> str:
        doc = self.library_doc()
        self.write_library(doc)
        self.state["result"] = {"slug": doc["slug"], "title": doc["title"]}
        return f"tours/{doc['slug']}"

    # driver
    def estimate(self) -> dict:
        pano_s, to_capture = self.dry_run()
        used, stop_at = self.month_loads()
        have = self.have_clips() if self.clips_root.exists() else 0
        est = estimate_from(pano_s, to_capture, used, stop_at, self.read_job().get("approvals"), have)
        opts = self.options()
        if not opts["clips"]:  # not chosen (or a sparse tour): nothing to approve for clips
            est.update(clips=0, clipsUsd=0.0)
            est["minutesByStage"]["clips"] = 0.0
            est["minutes"] = round(sum(v for k, v in est["minutesByStage"].items() if k != "drone"), 1)
            est["notes"] = [n for n in est["notes"] if "in-between" not in n and "clips wait" not in n] + \
                ["clips: not part of this tour (" + ("a drone-led tour: the drone film carries the ride between the stops"
                                                    if opts["streetview"] == "stops"
                                                    else "the player cross-fades the panoramas") + ")"]
        if not opts["drone"]:
            est["droneUsd"] = 0.0
            est["notes"] = [n for n in est["notes"] if not n.startswith("drone")] + ["drone: not part of this tour"]
        else:
            from . import cesium_render
            if cesium_render.drone_backend() == "cesium":
                est["droneUsd"] = 0.0
                d = (self.read_job().get("review") or {}).get("drone") or {}
                if d.get("backend") == "earthstudio":
                    line = f"drone: $0.00 ({d.get('waitNote') or 'Google Earth Studio Cloud Render'}; needs his Google sign-in)"
                else:
                    line = f"drone: $0.00 (local CesiumJS 3D Tiles render, ~{d.get('renderMin', '?')} min on this PC)"
                est["notes"] = [n for n in est["notes"] if not n.startswith("drone")] + [line]
            elif (self.read_job().get("review") or {}).get("drone"):
                # The review's figure, in the notes too (they said "a flat $1.00" beside the review's $1.21).
                est["droneUsd"] = round(self.drone_usd(), 2)
                d = self.read_job()["review"]["drone"]
                est["notes"] = [n for n in est["notes"] if not n.startswith("drone")] + [
                    f"drone: ${est['droneUsd']:.2f}, the review's: {d.get('flightMin', '?')} min of flying at "
                    f"{d.get('cruiseMps', '?')} m/s plus set-up and upload on AirGPU (the manager flies it, hands-on)"]
        (self.dir / "estimate.json").write_text(json.dumps(est, indent=1), encoding="utf-8")
        self.status.emit("estimate", "done", f"{est['panos']} panos, {est['streetViewLoads']} loads, {est['clips']} clips "
                         f"${est['clipsUsd']:.2f}, drone ${est['droneUsd']:.2f}, ~{est['minutes']:.0f} min", estimate=est)
        return est

    def run(self, estimate_only: bool = False) -> int:
        try:
            est = self.estimate()
        except Exception as e:  # noqa: BLE001
            self.status.emit("estimate", "error", f"{type(e).__name__}: {e}")
            return 1
        if estimate_only:
            return 0
        for key, _label in STAGES:
            if self.stage_state(key) in ("done", "skipped") and not (key == "clips" and self.stage_state(key) == "done"
                                                                    and not self.clips_complete()):
                # (a clips stage marked done short of its clips, as before Nov 17, 2026, is run again). A stage with
                # nothing to do on this run still says so, with its detail: tourd shows it done, not pending.
                old = self.state["stages"][key]
                self.status.emit(key, old["state"], old.get("detail", ""), 1.0 if old["state"] == "done" else None)
                continue
            if self.read_job().get("cancel"):
                for k in KEYS[KEYS.index(key):]:
                    if self.stage_state(k) not in ("done", "skipped"):
                        self.mark(k, "skipped", "cancelled")
                return 0
            if key in ("package", "upload", "library") and self.stage_state("streetview") != "done":
                return 0  # nothing to package yet (streetview blocked)
            if key in ("package", "upload", "library") and self.drone_required() and self.drone_film() is None:
                # A drone-led tour never reaches the library without its film: the three wait, and the runner sends a
                # Go once the film is in place (every earlier stage kept).
                for k in KEYS[KEYS.index(key):]:
                    if self.stage_state(k) != "done":
                        self.mark(k, "pending", DRONE_WAIT)
                return 0
            if key in ("upload", "library") and self.stage_state(KEYS[KEYS.index(key) - 1]) != "done":
                return 1
            self.mark(key, "running", "")
            try:
                detail = getattr(self, f"stage_{key}")(est)
            except Blocked as b:
                self.mark(key, "blocked", str(b), **({"needUsd": b.need_usd} if b.need_usd is not None else {}))
                if key == "streetview":
                    return 0
                self._repackage_if_new(key)
                continue
            except Exception as e:  # noqa: BLE001
                self.mark(key, "error", f"{type(e).__name__}: {e}"[:500])
                if key == "drone":
                    continue  # a tour without a drone film is still a tour
                return 1
            if detail.startswith("skipped:"):
                self.mark(key, "skipped", detail[len("skipped:"):])
            else:
                self.mark(key, "done", detail, 1.0)
            self._repackage_if_new(key)
        if self.state.get("result"):
            r = self.state["result"]
            self.status.emit("result", "done", r["slug"], slug=r["slug"], title=r["title"])
        return 0


def fs_value(v):
    """A Python value as a Firestore REST Value."""
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [fs_value(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {str(k): fs_value(x) for k, x in v.items()}}}
    raise TypeError(type(v))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job", nargs="?", help="the tourRequests document as JSON plus id")
    ap.add_argument("--status", required=True, help="status file: one JSON line per stage change is appended")
    ap.add_argument("--package", help="run from this already-captured package instead of the job's Rail")
    ap.add_argument("--estimate-only", action="store_true", help="write the estimate and stop")
    ap.add_argument("--no-spend", action="store_true", help="never run a paid stage, whatever the approvals say")
    ap.add_argument("--no-drone", action="store_true",
                    help="skip the drone stage (the chase path export queries Overpass and Overture: heavy on a busy PC)")
    a = ap.parse_args(argv)
    if not a.job and not a.package:
        ap.error("a job file or --package is needed")
    t = Tour(Path(a.job) if a.job else None, Status(Path(a.status)), a.package, a.no_spend, a.no_drone)
    if not t.pdir.joinpath("package.json").exists() and a.package:
        ap.error(f"no package {t.package} under {DATA / 'packages'}")
    return t.run(a.estimate_only)


if __name__ == "__main__":
    raise SystemExit(main())
