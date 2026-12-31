"""Ask the AI set up here (engine/ai.py) one small real question of each kind a tour asks, and show what came back.

    python -m tools.check_ai

About eight questions: on your subscriptions or on free AI they cost nothing, on OpenRouter well under a cent. Nothing is
kept: no cache is read or written, so a later tour asks for itself. JE_AI=google is refused here.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WISH = "old mills and factories along the harbour, a few churches, nothing about sports"
PLACES = [
    ("mill", "Harbour Flour Mill", "mill", "The Harbour Flour Mill was built in 1842 by the brothers Hart. Its steam engine drove "
     "twelve pairs of stones until 1911. The brick building burned in 1887 and was rebuilt within a year; today it holds flats."),
    ("church", "Church of Saint Anne", "church", "The Church of Saint Anne stands on the harbour. Its tower of 1794 was paid for by "
     "captains who had promised it during a storm. The bell came from a wrecked ship and still rings at noon."),
    ("field", "Dock Street Stadium", "stadium", "Dock Street Stadium is a football ground opened in 1996 with 9,000 seats."),
]
VIDEOS = [("History of the Harbour Flour Mill", "Town Archive", "How flour was made here from 1842 to 1911, with old photographs."),
          ("My weekend vlog", "Sam", "Food, shopping and five minutes at the harbour.")]


def main() -> int:
    from engine import ai, ambient, graderank as G, relang, seedarea, stopvideos as V
    if ai.choice() in (None, "google"):
        print("No onebrowser, OpenRouter or free AI is set up here (or JE_AI=google).")
        return 1
    api = G.asker()
    spend, ask, seen = G.Spend(model=api.model), api.ask, []

    def timed(prompt, schema=None, max_out=16384):
        t = time.time()
        try:
            return ask(prompt, schema, max_out)
        finally:
            seen.append(f"{time.time() - t:.0f} s, {getattr(api, 'last', None) or api.model}")
    api.ask = timed

    def wish():
        p = seedarea.plan_from_prompt(WISH, api, spend, cache=False)
        if p.get("source") == "fallback":
            raise RuntimeError(p.get("why"))
        return p

    def grades():
        cands = [{"id": i, "title": t, "kind": k, "source": "a made-up guide"} for i, t, k, _ in PLACES]
        text = {i: x for i, _, _, x in PLACES}
        _, info = G.relevance(WISH, cands, api=api, spend=spend, texts=lambda c: (text[c["id"]], "article"), ignore_cache=True)
        if info["ungraded"]:
            raise RuntimeError(f"{info['ungraded']} of {len(cands)} places have no grade")
        return "\n".join(f"{c['title']}: {G.letters_of(c['_grade'])}. {c['_grade']['r1']} | {c['_grade'].get('what')}" for c in cands)

    def translation():
        return next(iter(ambient.translate_texts([PLACES[1][3]], "es", spend, api).values()))

    def names():
        got = relang.model_names([{"id": "a", "title": "Πύργος Μούρτζινου", "kind": "tower"}],
                                 [{"id": "v", "title": "Η ιστορία της Μάνης"}], "en", api, spend)
        return got[0]["a"], got[1]["v"]

    def videos():
        items = [{"snippet": {"title": t, "channelTitle": c, "description": d}, "contentDetails": {"duration": "PT6M"}} for t, c, d in VIDEOS]
        got = V.Reader(api).read({"title": PLACES[0][1], "blurb": PLACES[0][3], "lat": 39.283, "lon": -76.594}, "Harbour Town", items)[0]
        if not all(got):
            raise RuntimeError(f"verdicts: {got}")
        return [(v["subject"], v["aboutShare"]) for v in got]

    def watching():
        if not isinstance(api, ai.Bloomwinnow):
            return "left out: only with a bloomwinnow key"
        t = time.time()     # YouTube's first video: 19 seconds at a zoo
        got = V.Watcher(api).judge("jNQXAC9IVRw", {"title": "San Diego Zoo"}, "San Diego", (0.0, 19.0), {"samePlace": True, "startS": 0})
        seen.append(f"{time.time() - t:.0f} s, {api.last}")
        return got

    bad = 0
    for name, fn in (("reading a wish", wish), ("grades and short texts", grades), ("a translation", translation),
                     ("names", names), ("choosing videos", videos), ("watching a video", watching)):
        seen.clear()
        try:
            print(f"ok      {name}: {fn()}", flush=True)
        except Exception as e:  # noqa: BLE001  every kind is tried
            bad += 1
            print(f"NOT OK  {name}: {type(e).__name__}: {str(e)[:300]}", flush=True)
        for s in seen:
            print(f"          {s}", flush=True)
    print(f"Paid: ${spend.usd:.4f}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
