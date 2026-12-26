"""Intent layer: a sentence becomes a validated journey request (docs/PLAN.md
"Intent layer"), then the deterministic planner runs it.

The model never emits coordinates: place names stay as queries and code
geocodes them. Two parsers fill the same schema:
- `model`: Claude with structured outputs, used only when ANTHROPIC_API_KEY is
  set in journey-engine/.env;
- `rules`: a deterministic keyword parser, used otherwise, so the pipeline
  runs without any model key. Every result says which path produced it.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_ID = "claude-opus-5-5"

THEMES = ["historic", "waterfront", "architecture", "industry"]
MODELS = {"foot": ["scenic-walk", "easy-walk"], "bike": ["scenic-ride"]}

# JSON Schema for the request (structured outputs and validation share it).
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["origin", "destination", "mode", "model", "theme", "stops", "perspective", "pace",
                 "constraints", "preferImagery"],
    "properties": {
        "origin": {"type": "object", "additionalProperties": False, "required": ["query"],
                   "properties": {"query": {"type": "string", "description": "Place name as written; never coordinates"}}},
        "destination": {"type": "object", "additionalProperties": False, "required": ["query"],
                        "properties": {"query": {"type": "string", "description": "Place name as written; never coordinates"}}},
        "mode": {"type": "string", "enum": ["foot", "bike"]},
        "model": {"type": "string", "enum": ["scenic-walk", "easy-walk", "scenic-ride"]},
        "theme": {"type": ["string", "null"], "enum": THEMES + [None]},
        "stops": {"type": "object", "additionalProperties": False, "required": ["count"],
                  "properties": {"count": {"type": "integer", "minimum": 0, "maximum": 8}}},
        "perspective": {"type": "string", "enum": ["air", "street"]},
        "pace": {"type": "string", "enum": ["stroll", "walk", "brisk", "ride"]},
        "constraints": {"type": "object", "additionalProperties": False, "required": ["maxDetourPct", "avoid"],
                        "properties": {"maxDetourPct": {"type": "number", "minimum": 0, "maximum": 150},
                                       "avoid": {"type": "array", "items": {"type": "string", "enum": ["stairs", "hills", "unpaved", "arterials"]}}}},
        "preferImagery": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

DEFAULTS = {"mode": "foot", "model": "scenic-walk", "theme": None, "stops": {"count": 5}, "perspective": "air",
            "pace": "walk", "constraints": {"maxDetourPct": 60, "avoid": []}, "preferImagery": 0.0}

_COORD = re.compile(r"-?\d{1,3}\.\d+\s*,\s*-?\d{1,3}\.\d+")
_COORD_KEYS = {"lat", "lon", "lng", "latitude", "longitude", "coordinates", "coords", "point"}


class IntentError(ValueError):
    pass


def validate(req: dict) -> dict:
    """Fill defaults, then check the request against SCHEMA. Rejects coordinates anywhere."""
    out = copy.deepcopy(DEFAULTS)
    for k, v in (req or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.lower() in _COORD_KEYS:
                    raise IntentError(f"{path}.{k}: requests carry place names, never coordinates")
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
    walk(out, "request")
    _check(out, SCHEMA, "request")
    for end in ("origin", "destination"):
        q = out[end]["query"].strip()
        if not q:
            raise IntentError(f"request.{end}.query is empty")
        if _COORD.search(q):
            raise IntentError(f"request.{end}.query looks like coordinates; give a place name")
        out[end]["query"] = q
    if out["model"] not in MODELS[out["mode"]]:
        raise IntentError(f"model {out['model']!r} does not fit mode {out['mode']!r} (use one of {MODELS[out['mode']]})")
    return out


def _check(v, schema, path):
    t = schema.get("type")
    types = t if isinstance(t, list) else [t]
    py = {"object": dict, "string": str, "integer": int, "number": (int, float), "array": list, "boolean": bool, "null": type(None)}
    if t and not any(isinstance(v, py[x]) and not (x in ("integer", "number") and isinstance(v, bool)) for x in types):
        raise IntentError(f"{path}: expected {t}, got {type(v).__name__}")
    if "enum" in schema and v not in schema["enum"]:
        raise IntentError(f"{path}: {v!r} is not one of {schema['enum']}")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if "minimum" in schema and v < schema["minimum"] or "maximum" in schema and v > schema["maximum"]:
            raise IntentError(f"{path}: {v} is outside [{schema.get('minimum')}, {schema.get('maximum')}]")
    if isinstance(v, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in v:
                raise IntentError(f"{path}.{k} is required")
        if schema.get("additionalProperties") is False:
            extra = set(v) - set(props)
            if extra:
                raise IntentError(f"{path}: unknown field(s) {sorted(extra)}")
        for k, sub in props.items():
            if k in v:
                _check(v[k], sub, f"{path}.{k}")
    if isinstance(v, list) and "items" in schema:
        for i, item in enumerate(v):
            _check(item, schema["items"], f"{path}[{i}]")


# --- rule-based parser ---------------------------------------------------------

_ENDPOINTS = re.compile(
    r"\bfrom\s+(?:the\s+)?(?P<a>.+?)\s+to\s+(?:the\s+)?(?P<b>.+?)"
    r"(?=\s+(?:past|via|along|with|through|by|and|that|which|for|while)\b|[,.;!?]|$)", re.I)


def _place(q: str) -> str:
    q = re.sub(r"\s+", " ", q.strip(" .,'\""))
    # Bias short names to the city the engine serves; code, not the model, adds it.
    if not re.search(r"\b(baltimore|maryland|md)\b", q, re.I):
        q = f"{q}, Baltimore"
    return q


def parse_rules(sentence: str) -> dict:
    s = sentence.strip()
    m = _ENDPOINTS.search(s)
    if not m:
        raise IntentError('could not find "from <place> to <place>" in the sentence')
    # Interests are read from the sentence minus the place names ("Inner Harbor"
    # is a destination, not a waterfront theme).
    low = (s[: m.start("a")] + " " + s[m.end("a"): m.start("b")] + " " + s[m.end("b"):]).lower()
    bike = bool(re.search(r"\b(bike|bicycle|cycle|cycling|ride|riding)\b", low))
    easy = bool(re.search(r"\b(easy|flat|gentle|level|accessible|stroller|wheelchair|no hills)\b", low))
    theme = None
    for name, pat in (("waterfront", r"\b(waterfront|harbou?r|promenade|water|river|bay|shore|pier)s?\b"),
                      ("historic", r"\b(histor\w*|heritage|1812|old|landmarks?|monuments?)\b"),
                      ("architecture", r"\b(architect\w*|buildings?)\b"),
                      ("industry", r"\b(industr\w*|factor(y|ies)|mills?)\b")):
        if re.search(pat, low):
            theme = name
            break
    n = re.search(r"\b(\d)\s+stops?\b", low)
    count = int(n.group(1)) if n else (3 if re.search(r"\b(quick|short)\b", low) else 5)
    street = bool(re.search(r"\b(street[- ]level|street view|on the ground)\b", low))
    req = {
        "origin": {"query": _place(m.group("a"))},
        "destination": {"query": _place(m.group("b"))},
        "mode": "bike" if bike else "foot",
        "model": "scenic-ride" if bike else ("easy-walk" if easy else "scenic-walk"),
        "theme": theme,
        "stops": {"count": count},
        "perspective": "street" if street else "air",
        "pace": "ride" if bike else ("stroll" if easy else "walk"),
        "constraints": {"maxDetourPct": 40 if bike else (25 if easy else 60),
                        "avoid": (["stairs", "hills"] if easy else []) + (["arterials"] if not bike and not easy else [])},
        "preferImagery": 0.7 if street else 0.0,
    }
    return req


# --- model parser --------------------------------------------------------------

SYSTEM = """You turn one sentence describing a journey in Baltimore into a journey request.
Rules:
- Copy place names as written into origin.query and destination.query. Never output coordinates or invent addresses.
- mode is bike for rides and cycling, otherwise foot. model: scenic-ride for bike; easy-walk when the sentence asks for easy, flat, gentle or accessible walking; otherwise scenic-walk.
- theme is the main interest if one is stated (historic, waterfront, architecture, industry), else null.
- stops.count is the number of stops asked for, or 5 when unstated.
- perspective is street when the sentence asks for street level, else air. preferImagery is 0.7 for street level, else 0.
- constraints.maxDetourPct: 60 for scenic walks, 25 for easy walks, 40 for rides. avoid lists only what the sentence implies."""


def _model_key() -> str | None:
    env = ROOT / ".env"
    if not env.exists():
        return None
    m = re.search(r"^ANTHROPIC_API_KEY=(.+)$", env.read_text(encoding="utf-8"), re.M)
    return m.group(1).strip() if m else None


def parse_model(sentence: str, api_key: str) -> dict:
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    resp = client.beta.messages.create(
        model=MODEL_ID,
        max_tokens=2000,
        system=SYSTEM,
        messages=[{"role": "user", "content": sentence}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        raise IntentError(f"the model declined: {getattr(resp.stop_details, 'explanation', '')}")
    text = "".join(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def parse(sentence: str, prefer: str = "auto") -> tuple[dict, str]:
    """Returns (validated request, parser used: 'model' or 'rules')."""
    key = _model_key() if prefer in ("auto", "model") else None
    if key:
        req, used = parse_model(sentence, key), "model"
    else:
        if prefer == "model":
            raise IntentError("ANTHROPIC_API_KEY is not set in .env")
        req, used = parse_rules(sentence), "rules"
    return validate(req), used


def narrate(stop: dict, api_key: str) -> dict | None:
    """Two spoken-style sentences grounded only on the stop's own caption and story."""
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    source = f"Title: {stop['title']}\nCaption: {stop.get('caption', '')}\nStory: {stop.get('story', '')}"
    resp = client.beta.messages.create(
        model=MODEL_ID,
        max_tokens=1000,
        system=("Write exactly two short sentences a guide could say aloud at this stop. Use only facts in the text "
                "provided; add nothing else. If the text has too little to say, restate what it has."),
        messages=[{"role": "user", "content": source}],
        output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    return {"text": text, "generatedBy": resp.model, "groundedOn": ["caption", "story"]} if text else None


def run(sentence: str, out_dir: Path, index: bool = True, prefer: str = "auto") -> dict:
    """Sentence -> request -> Rail (and optionally the imagery index)."""
    from .export import write_all
    from .planner import plan
    req, used = parse(sentence, prefer)
    rail = plan(req["origin"]["query"], req["destination"]["query"], req["mode"], req["model"], req["theme"],
                req["stops"]["count"], req["constraints"]["maxDetourPct"], prefer_imagery=req["preferImagery"])
    rail["request"] = {**req, "sentence": sentence, "parser": used}
    key = _model_key()
    for st in rail["stops"]:
        if key:
            g = narrate(st, key)
            if g:
                st["spoken"] = g
    paths = write_all(rail, out_dir)
    coverage = None
    if index:
        from .imagery import run as run_index
        coverage = run_index(rail["slug"], out_dir)["coverage"]
    return {"request": rail["request"], "parser": used, "slug": rail["slug"], "paths": {k: str(v) for k, v in paths.items()},
            "why": rail["stats"].get("why"), "stats": rail["stats"], "coverage": coverage,
            "stops": [{"title": s["title"], "s": s["s"], "caption": s.get("caption"), "sourceUrl": s["sourceUrl"]} for s in rail["stops"]],
            "narration": "model" if key else "none (no model key: captions and stories come from the source only)"}
