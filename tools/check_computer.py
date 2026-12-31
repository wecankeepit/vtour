"""Can this computer make a whole tour? Tries each program the engine needs on made-up data: no key, no account, nothing billed.

    python -m tools.check_computer [--frames 60]

It reads a sentence aloud into a file, takes one made-up panorama through the Street View capture (player/scripts/sv_capture.mjs),
films a made-up town through the film's own renderer (player/scripts/mesh_capture.mjs, engine/cesium_render.py's encoder) and says
how fast the graphics card drew it. Real tiles are heavier than the made-up town, so a real film takes longer than the time shown.
What it can't check: your keys, Google's billing, Firebase, and the lookups. Ports 4175 and 4190 must be free.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
LAT, LON = 39.29, -76.61
PORT, APP_PORT = 4190, 4175  # vite.worker.config.js: the page on 4175, its tiles from 4190

CAPTURE_PAGE = """<!doctype html><body style="margin:0"><canvas id="c"></canvas><script>
const c = document.getElementById('c'); c.width = c.height = 1024; const g = c.getContext('webgl'); let id = null;
window.__cap = { st: { objects: 1 }, init: async () => { if (!g) throw new Error('no WebGL in this browser'); },
  show: async (p) => { id = p; return { status: 'OK', panoId: p, ms: 0, lat: 0, lon: 0 }; },
  view: async (h, p) => { g.clearColor(h / 360, (p + 90) / 180, 0.5, 1); g.clear(g.COLOR_BUFFER_BIT);
    return new Promise((r) => requestAnimationFrame(() => r(1))); } };
</script>"""


def town_glb(n: int = 20) -> bytes:
    """n x n coloured blocks on a plain, one glTF binary (y up, metres)."""
    pos, col, idx = [], [], []

    def box(x0, x1, y0, y1, z0, z1, rgb):
        for face, shade in (((0, 1, 3, 2), .55), ((4, 6, 7, 5), .75), ((0, 4, 5, 1), .4), ((2, 3, 7, 6), 1.0), ((0, 2, 6, 4), .65), ((1, 5, 7, 3), .85)):
            b = len(pos)
            for k in face:
                pos.append(((x0, x1)[k >> 2], (y0, y1)[k >> 1 & 1], (z0, z1)[k & 1]))
                col.append((*(c * shade for c in rgb), 1.0))
            idx.extend((b, b + 1, b + 2, b, b + 2, b + 3))
    w = n * 30.0
    box(-w, w, -1, 0, -w, w, (.45, .6, .4))
    for i in range(n):
        for j in range(n):
            x, z = (i - n / 2) * 40, (j - n / 2) * 40
            box(x, x + 24, 0, 8 + (i * 7 + j * 13) % 40, z, z + 24, (.5 + (i % 5) / 10, .5 + (j % 4) / 8, .6))
    p = b"".join(struct.pack("<3f", *v) for v in pos)
    c = b"".join(struct.pack("<4f", *v) for v in col)
    t = struct.pack(f"<{len(idx)}I", *idx)
    lo, hi = [min(v[k] for v in pos) for k in range(3)], [max(v[k] for v in pos) for k in range(3)]
    doc = {"asset": {"version": "2.0", "copyright": "a made-up town"}, "extensionsUsed": ["KHR_materials_unlit"], "scene": 0,
           "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "COLOR_0": 1}, "indices": 2, "material": 0}]}],
           "materials": [{"extensions": {"KHR_materials_unlit": {}}, "doubleSided": True}],
           "buffers": [{"byteLength": len(p) + len(c) + len(t)}],
           "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(p)}, {"buffer": 0, "byteOffset": len(p), "byteLength": len(c)},
                           {"buffer": 0, "byteOffset": len(p) + len(c), "byteLength": len(t)}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(pos), "type": "VEC3", "min": lo, "max": hi},
                         {"bufferView": 1, "componentType": 5126, "count": len(pos), "type": "VEC4"},
                         {"bufferView": 2, "componentType": 5125, "count": len(idx), "type": "SCALAR"}]}
    j = json.dumps(doc).encode()
    j += b" " * (-len(j) % 4)
    body = p + c + t
    return struct.pack("<4sII", b"glTF", 2, 28 + len(j) + len(body)) + struct.pack("<I4s", len(j), b"JSON") + j \
        + struct.pack("<I4s", len(body), b"BIN\0") + body


def tileset() -> dict:
    """One tile at LAT, LON: its axes are east, north, up there (the WGS84 ellipsoid)."""
    la, lo = math.radians(LAT), math.radians(LON)
    sa, ca, so, co = math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)
    e2 = 6.69437999014e-3
    r = 6378137.0 / math.sqrt(1 - e2 * sa * sa)
    m = [-so, co, 0, 0, -sa * co, -sa * so, ca, 0, ca * co, ca * so, sa, 0, r * ca * co, r * ca * so, r * (1 - e2) * sa, 1]
    return {"asset": {"version": "1.1"}, "geometricError": 500,
            "root": {"transform": m, "boundingVolume": {"box": [0, 0, 25, 700, 0, 0, 0, 700, 0, 0, 0, 60]}, "geometricError": 0,
                     "refine": "REPLACE", "content": {"uri": "town.glb"}}}


@contextlib.contextmanager
def pages():
    files = {"/v1/3dtiles/root.json": ("application/json", json.dumps(tileset()).encode()),
             "/v1/3dtiles/town.glb": ("model/gltf-binary", town_glb()), "/capture.html": ("text/html", CAPTURE_PAGE.encode())}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            kind, body = files.get(self.path.split("?")[0], ("text/plain", None))
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a):
            pass
    s = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield
    finally:
        s.shutdown()
        s.server_close()


def is_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def last_lines(r: subprocess.CompletedProcess) -> str:
    return " | ".join((r.stdout + r.stderr).strip().splitlines()[-3:])[:500]


def check_programs() -> str:
    from engine.bake360 import ffmpeg_exe
    ff = ffmpeg_exe()
    if not ff:
        raise RuntimeError("ffmpeg is not installed")
    if not any(Path(ff).with_name(n).exists() for n in ("ffprobe", "ffprobe.exe")):
        raise RuntimeError(f"ffprobe is not beside {ff}")
    if not shutil.which("node"):
        raise RuntimeError("Node.js is not installed")
    if not (ROOT / "player" / "node_modules" / "vite").exists():
        raise RuntimeError("the player is not installed: cd player && npm install")
    return f"{ff}, Node.js {subprocess.run(['node', '--version'], capture_output=True, text=True).stdout.strip()}"


def check_memory() -> str:
    from engine import memguard
    free, own = memguard.status()
    if not math.isfinite(free):
        raise RuntimeError("free memory can't be read on this system")
    return f"{free:.1f} GB free" + ("" if free >= 5 else "; the film needs about 5 GB, close other programs first")


def check_voice() -> str:
    from engine import audio
    wav = audio.tts("Two places, and one walk between them.")
    x = audio.read_wav(wav)
    if len(x) < audio.SR or float(abs(x).max()) < 0.02:
        raise RuntimeError(f"{audio.credit()} wrote silence")
    return f"{audio.credit()}, {len(x) / audio.SR:.1f} s of speech"


def check_street_view(tmp: Path) -> str:
    (tmp / "sv.json").write_text(json.dumps({"face": 256, "panos": [{"panoId": "made-up", "heading": 0}]}))
    env = {**os.environ, "SV_APP": f"http://127.0.0.1:{PORT}", "SV_PACKAGES_DIR": str(tmp / "none")}
    r = subprocess.run(["node", str(ROOT / "player/scripts/sv_capture.mjs"), "capture", str(tmp / "sv.json"), str(tmp / "sv")],
                       capture_output=True, text=True, env=env, timeout=300)
    shots = sorted((tmp / "sv" / "made-up").glob("*.png"))
    if r.returncode or len(shots) != 11:
        raise RuntimeError(f"{len(shots)} of 11 views taken: {last_lines(r)}")
    from PIL import Image
    if len({Image.open(f).convert("RGB").getpixel((20, 20)) for f in shots}) < 8:
        raise RuntimeError("the views all look the same: the browser did not draw them")
    return "11 views of a made-up panorama"


def check_film(tmp: Path, frames: int) -> str:
    from engine import cesium_render as CR
    from engine import procs
    vite = subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--config", "vite.worker.config.js"], cwd=ROOT / "player",
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while not is_open(APP_PORT) and time.monotonic() < end:
            time.sleep(0.3)
        views = [{"name": f"{i:06d}", "lon": LON, "lat": LAT - 0.004 + 0.00002 * i, "h": 180, "heading": i * 0.3, "pitch": -25, "roll": 0,
                  "fov": 88} for i in range(frames)]
        (tmp / "film.json").write_text(json.dumps({"w": CR.DEFAULT_W, "h": CR.DEFAULT_H, "sse": 8, "views": views}))
        env = {**os.environ, "JE_PLAYER_URL": f"http://127.0.0.1:{APP_PORT}", "JE_TILES_DEBITED_BY": "cloudrender:check-computer"}
        if CR.env_config()["swiftshader"]:
            env["JE_ANGLE"] = "swiftshader"
        r = subprocess.run(["node", str(ROOT / "player/scripts/mesh_capture.mjs"), "frames", str(tmp / "film.json"), str(tmp / "film")],
                           capture_output=True, text=True, env=env, timeout=900)
    finally:
        if procs.WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(vite.pid)], capture_output=True)
        else:
            procs.kill_tree(vite.pid)
        vite.wait(30)
    log = json.loads((tmp / "film" / "capture-log.json").read_text(encoding="utf-8")) if (tmp / "film" / "capture-log.json").exists() else {}
    if r.returncode or log.get("views") != frames or log.get("unloaded"):
        raise RuntimeError(f"{log.get('views', 0)} of {frames} frames drawn: {last_lines(r)}")
    from PIL import Image
    im = Image.open(tmp / "film" / f"{frames // 2:06d}.jpg").convert("RGB")
    if len(set(im.resize((64, 36)).get_flattened_data() if hasattr(im, "get_flattened_data") else im.resize((64, 36)).getdata())) < 40:
        raise RuntimeError("the picture is nearly one colour: the town was not drawn")
    out = tmp / "film.mp4"
    subprocess.run(CR.encode_cmd(tmp / "film", out, fps=30, credit="A made-up town"), check=True, capture_output=True)
    from engine.fmp4seg import probe_frames
    n, _ = probe_frames(out)
    if n != frames:
        raise RuntimeError(f"the film has {n} frames, not {frames}")
    ms = (log["settleMs"] + log["shotMs"]) / frames
    gl = str(log.get("gl"))
    slow = any(w in gl.lower() for w in ("swiftshader", "llvmpipe", "basic render"))
    if slow:
        raise RuntimeError(f"drawn, but without a graphics card ({ms:.0f} ms a frame by {gl}): a real film would take days")
    return f"{frames} frames at {ms:.0f} ms each, drawn by {gl}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--keep", type=Path, help="copy the made-up film here")
    a = ap.parse_args(argv)
    bad = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t, pages():
        tmp = Path(t)
        for name, fn in (("programs", check_programs), ("memory", check_memory), ("voice", check_voice),
                         ("Street View capture", lambda: check_street_view(tmp)), ("film", lambda: check_film(tmp, a.frames))):
            try:
                print(f"ok      {name}: {fn()}", flush=True)
            except Exception as e:  # noqa: BLE001  every part is tried, whatever the one before did
                bad += 1
                print(f"NOT OK  {name}: {e}", flush=True)
        if a.keep and (tmp / "film.mp4").exists():
            shutil.copy(tmp / "film.mp4", a.keep)
    print("This computer has what a whole tour needs." if not bad else f"{bad} part(s) need attention first.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
