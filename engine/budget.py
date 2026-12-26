"""Dynamic Street View loads this month, from the capture logs.

Every capture run writes data/passes/<slug>/capture-log*.json (before
2026-11-04: data/captures/<slug>/; calibration and indoor probes write
calibrate-log.json and probe-log.json). Each pano the
driver shows is one billable load (Google bills Dynamic Street View per
panorama), counted as the larger of the panorama changes the page saw and the
panos it reports OK. Copies of the same run (same startedAt) count once. Runs
whose log was lost are entered by hand in data/loads-ledger.json:

    [{"date": "2026-10-22", "loads": 440, "note": "Penn run 1, capture log lost when the session ended"}]

Free tier: 5,000 a month (Pro SKU); the journey command stops at STOP_AT.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
FREE_PER_MONTH = 5000
STOP_AT = 4000
LEDGER = SHARED / "data" / "loads-ledger.json"


def month_to_date(month: str | None = None) -> dict:
    from .quotaday import month as pacific_month, month_of
    month = month or pacific_month()  # Google's month: US Pacific (engine/quotaday.py)
    seen, runs = set(), []
    roots = {r / "data" / d for r in (ROOT, SHARED) for d in ("passes", "captures")}
    for root in roots:
        for f in sorted(root.glob("*/*-log*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            started = d.get("startedAt") or ""
            key = (f.parent.name, started)
            if month_of(started) != month or key in seen:  # startedAt is UTC ISO (sv_capture.mjs)
                continue
            seen.add(key)
            ok = sum(1 for p in d.get("panos", []) if p.get("status") == "OK")
            changes = (d.get("state") or {}).get("panoChanges") or 0
            runs.append({"slug": f.parent.name, "startedAt": started, "loads": max(ok, changes)})
    ledger = []
    if LEDGER.exists():
        ledger = [e for e in json.loads(LEDGER.read_text(encoding="utf-8")) if str(e.get("date", "")).startswith(month)]
    total = sum(r["loads"] for r in runs) + sum(int(e["loads"]) for e in ledger)
    return {"month": month, "loads": total, "free": FREE_PER_MONTH, "stopAt": STOP_AT, "runs": runs, "ledger": ledger}
