"""A cloud render worker's loop (engine/cloudrender.py): for each chunk in its list that has no done object, render the chunk's views
with the same driver the PC uses (player/scripts/mesh_capture.mjs in serve mode: one Chrome, one loaded tileset, one root request,
trimmed every 300 views), encode the chunk MP4 as the PC does (crf 20, the credit line burned in), upload it, and make its done
object (the first to create it wins: `--no-clobber`). Leaves after SESSION_S, before Google's three hours; the PC may start a
replacement. Standard library only; the gcloud and ffmpeg commands go through `run` so the tests can stand in for them.

    python3 worker.py --job job.json --worker 0 [--root /root/remote]
"""
import argparse
import collections
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def default_run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def best_credit(credits: dict) -> str:
    """The most frequent credit string, with Google first (the PC's cesium_render.best_credit_line)."""
    counts = {}
    for text, n in (credits or {}).items():
        t = " ".join(str(text or "").split())
        if t:
            counts[t] = counts.get(t, 0) + int(n or 1)
    if not counts:
        return "Google"
    top = max(counts.items(), key=lambda kv: kv[1])[0]
    return top[:140] if "google" in top.lower() else ("Google · " + top)[:140]


def encode_cmd(frames_dir: Path, out: Path, *, fps: int, start: int, frames: int, credit_file: Path, crf: int = 20) -> list:
    """The chunk MP4 as cesium_render.encode_cmd makes it (libx264 medium, crf 20, the credit line bottom right); only the font file
    differs (this machine's DejaVu, the PC's Segoe UI)."""
    vf = ("setsar=1,drawbox=x=iw-min(iw-16\\,520)-10:y=ih-30:w=min(iw-16\\,520):h=22:color=black@0.48:t=fill,"
          f"drawtext=fontfile={FONT}:textfile={credit_file}:x=w-tw-16:y=h-25:fontsize=13:fontcolor=white@0.92")
    return ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(int(fps)), "-start_number", str(int(start)),
            "-i", str(Path(frames_dir) / "%06d.jpg"), "-frames:v", str(int(frames)), "-an", "-vf", vf, "-c:v", "libx264", "-preset", "medium",
            "-crf", str(crf), "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-movflags", "+faststart", "-threads", "3", str(out)]


class Bucket:
    """The job bucket through the gcloud CLI (the attached account is its only credential)."""

    def __init__(self, name: str, run=default_run):
        self.name, self.run = name, run

    def url(self, obj: str) -> str:
        return f"gs://{self.name}/{obj}"

    def exists(self, obj: str) -> bool:
        return self.run(["gcloud", "storage", "ls", self.url(obj)]).returncode == 0

    def get(self, obj: str, dst: Path) -> None:
        r = self.run(["gcloud", "storage", "cp", self.url(obj), str(dst)])
        if r.returncode:
            raise RuntimeError(f"cannot read {obj}: {(r.stderr or '')[-200:]}")

    def put(self, src: Path, obj: str, no_clobber: bool = False) -> bool:
        cmd = ["gcloud", "storage", "cp", *(["--no-clobber"] if no_clobber else []), str(src), self.url(obj)]
        r = self.run(cmd)
        if r.returncode:
            raise RuntimeError(f"cannot write {obj}: {(r.stderr or '')[-200:]}")
        return True


class Session:
    """mesh_capture.mjs serve: one job path a line in, one '@@{json}' line out."""

    def __init__(self, root: Path, frames: Path, spec: dict, popen=subprocess.Popen, env: dict | None = None):
        self.root, self.frames = Path(root), Path(frames)
        self.frames.mkdir(parents=True, exist_ok=True)
        spec_f = self.root / "session.json"
        spec_f.write_text(json.dumps(spec), encoding="utf-8")
        self.t0 = time.time()
        self.tail = collections.deque(maxlen=25)
        self.proc = popen(["node", str(self.root / "player" / "scripts" / "mesh_capture.mjs"), "serve", str(spec_f), str(self.frames)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                          env={**os.environ, **(env or {})}, cwd=str(self.root / "player"))
        self.reply()   # ready

    def reply(self) -> dict:
        while True:
            line = self.proc.stdout.readline()
            if not line:
                tail = " | ".join(self.tail)[-1500:]
                raise RuntimeError(f"the capture driver ended (exit {self.proc.poll()}); its last lines: {tail}")
            if line.startswith("@@"):
                return json.loads(line[2:])
            line = line.rstrip()
            self.tail.append(line[:300])
            print("driver: " + line[:300], flush=True)

    def run(self, job_file: Path) -> dict:
        self.proc.stdin.write(str(job_file) + chr(10))
        self.proc.stdin.flush()
        r = self.reply()
        if not r.get("ok"):
            raise RuntimeError(f"capture failed: {r.get('error', r)}")
        return r

    def age_s(self) -> float:
        return time.time() - self.t0

    def close(self) -> None:
        try:
            self.proc.stdin.write("quit" + chr(10))
            self.proc.stdin.flush()
            self.proc.wait(timeout=60)
        except Exception:  # noqa: BLE001
            self.proc.kill()


def run_worker(cfg: dict, worker: int, root: Path, *, bucket: Bucket, session_factory=Session, run=default_run, clock=time.time,
               log=print) -> int:
    """Renders this worker's list. Returns the number of chunks it finished."""
    root = Path(root)
    mine = [int(i) for i in cfg["lists"][worker]]
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    os.environ["JE_TILES_DEBITED_BY"] = cfg["debitedBy"]
    sess, finished = None, 0
    try:
        for i in mine:
            if bucket.exists(f"done/{i:04d}.json"):
                continue
            if sess is not None and sess.age_s() > cfg.get("sessionS", 8640):
                log("session window reached; leaving (the PC starts a replacement if the chunks are still needed)")
                break
            job_f = work / f"chunk-{i:04d}.job.json"
            bucket.get(f"chunk-jobs/{i:04d}.json", job_f)
            job = json.loads(job_f.read_text(encoding="utf-8"))
            if sess is None:
                sess = session_factory(root, work / "frames", {"w": job["w"], "h": job["h"], "sse": job.get("sse", 8)},
                                       env={"JE_PLAYER_URL": "http://127.0.0.1:4175", "JE_MESH_SCREENSHOT": "1"})
            sess.run(job_f)
            cap = json.loads((work / "frames" / "capture-log.json").read_text(encoding="utf-8"))
            credit_f = work / "credit.txt"
            credit_f.write_text(best_credit(cap.get("credits")), encoding="utf-8")
            first = int(job["views"][0]["name"])
            mp4 = work / f"chunk-{i:04d}.mp4"
            r = run(encode_cmd(work / "frames", mp4, fps=int(cfg.get("fps", 30)), start=first, frames=len(job["views"]),
                               credit_file=credit_f, crf=int(cfg.get("crf", 20))))
            if r.returncode:
                raise RuntimeError(f"ffmpeg failed on chunk {i}: {(r.stderr or '')[-200:]}")
            data = mp4.read_bytes()
            bucket.put(mp4, f"chunks/{i:04d}.mp4")
            done_f = work / f"done-{i:04d}.json"
            done_f.write_text(json.dumps({"by": f"worker-{worker}", "index": i, "frames": len(job["views"]), "bytes": len(data),
                                          "md5": hashlib.md5(data).hexdigest(), "credit": credit_f.read_text(encoding="utf-8"),
                                          "at": clock()}), encoding="utf-8")
            bucket.put(done_f, f"done/{i:04d}.json", no_clobber=True)    # after the MP4 is whole: the PC fetches on this
            for v in job["views"]:
                (work / "frames" / f"{v['name']}.jpg").unlink(missing_ok=True)
            mp4.unlink(missing_ok=True)
            finished += 1
            log(f"chunk {i} done ({finished} of {len(mine)} in this worker's list)")
    finally:
        if sess is not None:
            sess.close()
    return finished


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    ap.add_argument("--worker", type=int, required=True)
    ap.add_argument("--root", default="/root/remote")
    a = ap.parse_args()
    cfg = json.loads(Path(a.job).read_text(encoding="utf-8"))
    n = run_worker(cfg, a.worker, Path(a.root), bucket=Bucket(cfg["bucket"]))
    print(f"worker {a.worker}: {n} chunks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
