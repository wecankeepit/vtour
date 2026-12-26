"""Upload the seeding dry run (data/seed-dryrun/<case>/candidates.json and routes.json, worker3's and worker2's) to
the private bucket under seedlab/, where the web app's review page (?seedlab=<case>, webapp/src/seed/) reads them
with the owner's sign-in (storage.rules: the owner reads everything; nothing else changes). A new run needs no
rebuild or deploy: upload again and reload the page.

Per case: seedlab/<case>/candidates.json, then routes.json (when there is one), then seedlab/index.json last, the
case list the page's switcher shows ({cases: [{case, label, mode, prompt, from, to, updatedAt, hasRoutes}]}), merged
with the cases already listed there so uploading one case keeps the others. A file that does not parse, or a
candidates file without from, to and a candidates list, stops the upload before anything is sent. Objects already
up with the same bytes are skipped. Authenticates as engine.webupload does (gcloud's own login).

    .venv\\Scripts\\python -m engine.seedlab_upload [case ...] [--src data/seed-dryrun] [--dry-run]
        [--bucket your-project-id.firebasestorage.app] [--drop <case>]
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import time
import urllib.error
from pathlib import Path

from .webupload import Gcs

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "seedlab"
CASE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$", re.I)


def log(m: str) -> None:
    print(f"[seedlab] {m}", flush=True)


def _end(p) -> dict | None:
    try:
        lat, lon = float(p["lat"]), float(p["lon"])
    except (TypeError, KeyError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"lat": lat, "lon": lon, "label": str(p.get("label") or "")[:200]}


def check_case(d: Path) -> tuple[dict, dict | None]:
    """A case folder's two files, parsed and checked: (candidates, routes or None). Raises ValueError on a bad one."""
    name = d.name
    if not CASE_RE.match(name):
        raise ValueError(f"{name}: not a case name the page accepts (letters, digits, . _ -)")
    try:
        cands = json.loads((d / "candidates.json").read_text(encoding="utf-8"))
    except OSError as e:
        raise ValueError(f"{name}: no candidates.json ({e})") from e
    except ValueError as e:
        raise ValueError(f"{name}/candidates.json does not parse: {e}") from e
    if not isinstance(cands, dict) or not isinstance(cands.get("candidates"), list) or not _end(cands.get("from")) \
            or not _end(cands.get("to")):
        raise ValueError(f"{name}/candidates.json needs from, to (lat, lon) and a candidates list")
    routes = None
    rf = d / "routes.json"
    if rf.exists():
        try:
            routes = json.loads(rf.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ValueError(f"{name}/routes.json does not parse: {e}") from e
        if not isinstance(routes, dict) or not isinstance(routes.get("alternatives", []), list):
            raise ValueError(f"{name}/routes.json needs an alternatives list")
    return cands, routes


def index_entry(name: str, cands: dict, routes: dict | None, updated: str) -> dict:
    return {"case": name, "label": str(cands.get("label") or "")[:120], "mode": str(cands.get("mode") or "")[:40],
            "prompt": str(cands.get("prompt") or "")[:300], "from": _end(cands.get("from")), "to": _end(cands.get("to")),
            "updatedAt": updated, "hasRoutes": routes is not None}


def merge_index(old: dict | None, new: list[dict], drop: set[str] = frozenset()) -> dict:
    """The case list: the old entries not replaced or dropped, then the new, sorted by case name."""
    keep = {e["case"]: e for e in ((old or {}).get("cases") or []) if isinstance(e, dict) and e.get("case")}
    for e in new:
        keep[e["case"]] = e
    for c in drop:
        keep.pop(c, None)
    return {"cases": [keep[k] for k in sorted(keep)]}


def _md5(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data).digest()).decode()


def put(g, name: str, data: bytes, tmp: Path) -> bool:
    """Upload bytes as a JSON object unless the same bytes are there; True when sent."""
    m = g.meta(name)
    if m and m.get("md5Hash") == _md5(data) and (m.get("metadata") or {}).get("firebaseStorageDownloadTokens"):
        return False
    tmp.write_bytes(data)
    g.upload(tmp, name, "application/json")
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="*", help="case folders to upload (default: every folder in --src)")
    ap.add_argument("--src", default=str(ROOT / "data" / "seed-dryrun"))
    ap.add_argument("--bucket", default="your-project-id.firebasestorage.app")
    ap.add_argument("--drop", action="append", default=[], help="remove a case from the page's list (its files stay)")
    ap.add_argument("--dry-run", action="store_true", help="check the files and print the plan; send nothing")
    a = ap.parse_args(argv)
    src = Path(a.src)
    names = a.cases or sorted(p.name for p in src.iterdir() if p.is_dir() and (p / "candidates.json").exists())
    if not names and not a.drop:
        raise SystemExit(f"no case folders with a candidates.json in {src}")
    checked = []
    for n in names:
        d = src / n
        cands, routes = check_case(d)  # every case checked before anything is sent
        files = [("candidates.json", (d / "candidates.json").read_bytes())] + ([("routes.json", (d / "routes.json").read_bytes())] if routes else [])
        updated = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max((d / f).stat().st_mtime for f, _ in files)))
        checked.append((n, files, index_entry(n, cands, routes, updated)))
        log(f"{n}: {len(cands['candidates'])} candidates, {len((routes or {}).get('alternatives') or [])} alternatives"
            + ("" if routes else " (no routes.json yet)") + f", {sum(len(b) for _, b in files) / 1024:.0f} KB")
    if a.dry_run:
        log("dry run: nothing sent")
        return 0
    g = Gcs(a.bucket)
    tmp = ROOT / "data" / "tmp" / "seedlab-upload.json"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    sent = 0
    for n, files, _ in checked:
        for f, data in files:
            sent += put(g, f"{PREFIX}/{n}/{f}", data, tmp)
    try:
        old = json.loads(g.get(f"{PREFIX}/index.json"))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        old = None
    except ValueError:
        old = None
    idx = merge_index(old, [e for _, _, e in checked], set(a.drop))
    sent += put(g, f"{PREFIX}/index.json", json.dumps(idx, indent=1, ensure_ascii=False).encode("utf-8"), tmp)
    tmp.unlink(missing_ok=True)
    log(f"{sent} objects sent; the page lists {len(idx['cases'])} cases: {', '.join(e['case'] for e in idx['cases'])}")
    log("open https://your-project-id.web.app/?seedlab=" + (checked[0][0] if checked else idx["cases"][0]["case"] if idx["cases"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
