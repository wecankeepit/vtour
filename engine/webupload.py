"""Upload a v-tour web package (engine/webexport.py, data/web/<slug>/) to Firebase Storage under
tours/<slug>/, and set the bucket's CORS so the hosted app can read panoramas into WebGL.

Each object gets its own random Firebase download token (metadata firebaseStorageDownloadTokens), which
the app's getDownloadURL needs. Only the signed-in owner can obtain them (storage.rules). Objects that are
already up with the same size and MD5 are skipped, so a rerun resumes. It authenticates with the gcloud
CLI's own login (`gcloud auth print-access-token`), as you@example.com.

    .venv\\Scripts\\python -m engine.webupload <slug> [--data <data dir>] [--bucket your-project-id.firebasestorage.app]
        [--cors webapp/storage-cors.json] [--dry-run]
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://storage.googleapis.com"
TYPES = {".mp4": "video/mp4", ".m4s": "video/iso.segment", ".m4a": "audio/mp4", ".jpg": "image/jpeg", ".png": "image/png", ".json": "application/json"}


def log(m: str) -> None:
    print(f"[webupload] {m}", flush=True)


class TokenError(RuntimeError):
    """gcloud gave no token this time (busy PC, a login that needs renewing): the caller may try again."""


class Gcs:
    def __init__(self, bucket: str):
        self.bucket = bucket
        self._tok, self._at = None, 0.0
        self._lock = threading.Lock()   # several upload threads share one token

    def token(self) -> str:
        with self._lock:
            if not self._tok or time.time() - self._at > TOKEN_LIFE_S:
                self._tok, self._at = self._fetch_token(), time.time()
            return self._tok

    def _fetch_token(self) -> str:
        exe = shutil.which("gcloud") or shutil.which("gcloud.cmd") or "gcloud"
        # stdin closed: gcloud otherwise waits on an inherited pipe (a tool runner's) until the timeout.
        try:
            r = subprocess.run([exe, "auth", "print-access-token"], capture_output=True, text=True, timeout=60,
                               shell=exe.endswith(".cmd"), stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TokenError("gcloud auth print-access-token timed out (a busy PC)") from None
        if r.returncode != 0 or not r.stdout.strip():
            raise SystemExit(f"gcloud auth print-access-token failed: {r.stderr.strip()[:300]} (run: gcloud auth login)")
        return r.stdout.strip()

    def _expire(self, used: str) -> None:
        """The token a request was sent with was refused: drop it unless another thread already replaced it."""
        with self._lock:
            if self._tok == used:
                self._tok = None

    def req(self, method: str, url: str, data=None, headers=None, timeout=600, _retry: bool = True):
        tok = self.token()
        h = {"Authorization": f"Bearer {tok}", **(headers or {})}
        rq = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(rq, timeout=timeout) as r:
                body = r.read()
                return r.status, dict(r.headers), body
        except urllib.error.HTTPError as e:
            # gcloud hands out its cached token until that expires, so the one fetched up to 30 min ago can run out
            # first: a 401 fetches a new one and sends the request once more (LA's inset upload stopped at file 275 on
            # one, 2026-11-24; tourd's Firestore calls do the same since 2026-11-12; Baltimore's, 2026-11-29 23:42).
            if e.code == 401 and _retry:
                self._expire(tok)
                return self.req(method, url, data, headers, timeout, _retry=False)
            raise

    def meta(self, name: str) -> dict | None:
        url = f"{API}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}"
        try:
            return json.loads(self.req("GET", url)[2])
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def set_cache(self, name: str, cache: str) -> None:
        """Change an object's Cache-Control in place (metadata only, the bytes stay)."""
        url = f"{API}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}"
        self.req("PATCH", url, json.dumps({"cacheControl": cache}).encode(), {"Content-Type": "application/json"})

    def upload(self, path: Path, name: str, ctype: str) -> None:
        """Resumable upload (any size) with the download token in the object metadata."""
        meta = {"name": name, "contentType": ctype, "cacheControl": cache_control(name),
                "metadata": {"firebaseStorageDownloadTokens": str(uuid.uuid4())}}
        url = f"{API}/upload/storage/v1/b/{self.bucket}/o?uploadType=resumable"
        _, hdr, _ = self.req("POST", url, json.dumps(meta).encode(), {"Content-Type": "application/json; charset=UTF-8",
                                                                      "X-Upload-Content-Type": ctype,
                                                                      "X-Upload-Content-Length": str(path.stat().st_size)})
        loc = hdr.get("Location") or hdr.get("location")
        self.req("PUT", loc, path.read_bytes(), {"Content-Type": ctype}, timeout=1800)

    def create_if_absent(self, name: str, data: bytes, ctype: str = "application/json") -> bool:
        """Create the object only if there is none (ifGenerationMatch=0): True when this call made it, False when it was
        already there (the other claimant won). The engine's meet-in-the-bucket 'first wins'."""
        url = (f"{API}/upload/storage/v1/b/{self.bucket}/o?uploadType=media&ifGenerationMatch=0&"
               f"name={urllib.parse.quote(name, safe='')}")
        try:
            self.req("POST", url, data, {"Content-Type": ctype})
            return True
        except urllib.error.HTTPError as e:
            if e.code == 412:
                return False
            raise

    def get(self, name: str) -> bytes:
        """An object's bytes."""
        return self.req("GET", f"{API}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}?alt=media")[2]

    def list(self, prefix: str) -> list[str]:
        """The names of the objects under prefix, every page."""
        names, token = [], None
        while True:
            q = {"prefix": prefix, "fields": "items(name),nextPageToken", "maxResults": "1000",
                 **({"pageToken": token} if token else {})}
            doc = json.loads(self.req("GET", f"{API}/storage/v1/b/{self.bucket}/o?{urllib.parse.urlencode(q)}")[2] or b"{}")
            names += [it["name"] for it in doc.get("items") or []]
            token = doc.get("nextPageToken")
            if not token:
                return names

    def delete(self, name: str) -> None:
        try:
            self.req("DELETE", f"{API}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}")
        except urllib.error.HTTPError as e:
            if e.code != 404:  # already gone
                raise

    def set_cors(self, cors: list) -> None:
        url = f"{API}/storage/v1/b/{self.bucket}?fields=cors"
        self.req("PATCH", url, json.dumps({"cors": cors}).encode(), {"Content-Type": "application/json"})


def cache_control(name: str) -> str:
    """JSON (the manifest, track, inlay, segment lists) changes in place when a tour is updated: revalidate on
    every load. Media files keep a day's cache."""
    return "private, no-cache" if name.lower().endswith(".json") else "private, max-age=86400"


TOKEN_LIFE_S = 1800  # gcloud's token lives an hour; ours is fetched again after half of it
LIMIT_GB = 2.0  # a package over this is refused unless the caller passes a larger --limit-gb


def package_files(src: Path) -> list[Path]:
    """The files of a web package the player needs: not the local stamps (*.src) or half-written files, and not a
    progressive drone/drone.mp4 when the manifest streams the film from drone/seg/ (the player has used only the
    segments since 821add1; an old package may still hold the copy)."""
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.name.endswith((".tmp", ".src")) and ".tmp." not in p.name
                   and p.name != "finish.json")
    mf = src / "manifest.json"
    try:
        segs = bool(((json.loads(mf.read_text(encoding="utf-8")) or {}).get("drone") or {}).get("segments"))
    except (OSError, ValueError):
        segs = False
    if segs:
        files = [p for p in files if p.relative_to(src).as_posix() != "drone/drone.mp4"]
    return files


def md5_b64(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode()


UPLOAD_THREADS = 6   # the final pass; the stream during a render uses 3 (engine/dronefinish.py) so the tile fetching is not starved
RETRY_WAIT_S = 5.0


def send_one(g, p: Path, name: str) -> tuple[str, int]:
    """One object: skipped when it is up with the same size, md5 and a download token (a Cache-Control that differs is set
    in place), else uploaded. ("skipped"|"recached"|"uploaded", bytes sent)."""
    m = g.meta(name)
    if m and int(m.get("size", -1)) == p.stat().st_size and m.get("md5Hash") == md5_b64(p)             and (m.get("metadata") or {}).get("firebaseStorageDownloadTokens"):
        if m.get("cacheControl") != cache_control(name):
            g.set_cache(name, cache_control(name))
            return "recached", 0
        return "skipped", 0
    g.upload(p, name, TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    return "uploaded", p.stat().st_size


def upload_all(g, files: list[Path], src: Path, slug: str, threads: int = UPLOAD_THREADS, progress: bool = False,
               tries: int = 4, sleep=time.sleep, out=log) -> dict:
    """Every file to tours/<slug>/ with `threads` at a time; the manifest only after all the others are there, so a
    half-done upload never advertises files that are missing. Each object is tried `tries` times (a token that ran out
    is renewed by Gcs.req; a dropped connection or a busy gcloud is waited out); one that still fails is reported and
    the manifest is not sent. Resumable: what is already up with the same md5 is skipped."""
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    first = [p for p in files if p.name != "manifest.json"]
    last = [p for p in files if p.name == "manifest.json"]
    total = len(files)
    stat = {"uploaded": 0, "skipped": 0, "recached": 0, "sent": 0}
    failed: list[str] = []
    lock = threading.Lock()
    done = [0]

    def one(p: Path) -> None:
        name = f"tours/{slug}/{p.relative_to(src).as_posix()}"
        last_err = None
        for attempt in range(tries):
            try:
                kind, nbytes = send_one(g, p, name)
                break
            except (OSError, RuntimeError, urllib.error.URLError, TimeoutError) as e:   # HTTPError is a URLError
                code = getattr(e, "code", None)
                if code is not None and code not in (401, 408, 429) and code < 500:
                    with lock:
                        failed.append(f"{name}: HTTP {code}")
                    return
                last_err = e
                sleep(RETRY_WAIT_S * (attempt + 1))
        else:
            with lock:
                failed.append(f"{name}: {type(last_err).__name__}: {str(last_err)[:120]}")
            return
        with lock:
            stat[kind] += 1
            stat["sent"] += nbytes
            done[0] += 1
            if kind == "uploaded" and stat["uploaded"] % 25 == 0:
                out(f"{stat['uploaded']} uploaded ({stat['sent'] / 2**20:.0f} MB, "
                    f"{stat['sent'] / 2**20 / max(time.time() - t0, 1):.1f} MB/s), {stat['skipped']} already there")
            if progress:  # one line per object, read by engine/tourgen.py as the upload runs
                out(f"progress {done[0]}/{total}")

    with ThreadPoolExecutor(max_workers=max(1, int(threads))) as pool:
        list(pool.map(one, first))
    if failed:
        out(f"{len(failed)} objects failed, so the manifest was NOT sent: " + "; ".join(failed[:5]))
        raise SystemExit(f"upload incomplete: {len(failed)} of {total} objects failed (first: {failed[0]})")
    for p in last:
        one(p)
    if failed:
        raise SystemExit(f"upload incomplete: {failed[0]}")
    return {**stat, "seconds": time.time() - t0}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--bucket", default="your-project-id.firebasestorage.app")
    ap.add_argument("--cors", default=str(ROOT / "webapp" / "storage-cors.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default=None,
                    help="comma-separated paths in the package to upload (a folder ends with /), e.g. drone/seg/,manifest.json")
    ap.add_argument("--threads", type=int, default=int(os.environ.get("JE_UPLOAD_THREADS") or UPLOAD_THREADS),
                    help="objects sent at a time (default 6, or JE_UPLOAD_THREADS)")
    ap.add_argument("--progress", action="store_true", help="print 'progress k/N' after each object (engine/tourgen.py)")
    ap.add_argument("--limit-gb", type=float, default=LIMIT_GB,
                    help="refuse a package larger than this (default 2; tourgen passes the review's film size plus 20%%)")
    a = ap.parse_args()
    src = Path(a.data) / "web" / a.slug
    files = package_files(src)
    if a.only:
        want = [w.strip() for w in a.only.split(",") if w.strip()]
        files = [p for p in files if any(p.relative_to(src).as_posix() == w or (w.endswith("/") and
                                         p.relative_to(src).as_posix().startswith(w)) for w in want)]
    total = sum(p.stat().st_size for p in files)
    log(f"{len(files)} files, {total / 2**20:.0f} MB from {src}")
    if total > a.limit_gb * 2**30:
        raise SystemExit(f"{total / 2**30:.2f} GB is over the {a.limit_gb:g} GB limit: ask the manager first")
    if a.dry_run:
        return 0
    g = Gcs(a.bucket)
    cors = json.loads(Path(a.cors).read_text(encoding="utf-8"))
    g.set_cors(cors)
    log(f"CORS set on gs://{a.bucket}: {cors[0]['origin']}")
    res = upload_all(g, files, src, a.slug, threads=a.threads, progress=a.progress)
    log(f"done: {res['uploaded']} uploaded ({res['sent'] / 2**20:.0f} MB) and {res['skipped']} already there "
        f"({res['recached']} given a new Cache-Control) in {res['seconds']:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
