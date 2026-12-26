// The seeding dry run's review (seedlab; the owner, 2026-11-24: stops found in an area around A and B first,
// then routes through the most interesting of them, each stop bringing the tourer closer to B). Pure: the
// two files a case has (data/seed-dryrun/<case>/candidates.json and routes.json, worker3's and worker2's),
// read into what the page and its map show, and the numbers it prints. The route choices (three
// alternatives and the live tour's stops) are shaped for reuse by the wizard's "pick one of three routes".
//
// candidates.json: {case, mode, prompt, from: {lat, lon, label}, to, area: {factor, outline: [[lon, lat]]},
//   plan: {criteria: [{text, judgedBy: string|null}], stopsWanted, ...how fame was weighted},
//   candidates: [{id, name, lat, lon, kind, source, sourceUrl, blurb, sitelinks, atlasObscura,
//   relevance, notability, score, freeRank, grade, why, rank}], currentStops: [{name, lat, lon}]}
// routes.json: {case, directS, directM, alternatives: [{key, budget, driveS, driveM, interest, stops: [{id,
//   name, lat, lon, score, grade, addedS, toBS}], line: [[lon, lat]], estimates}], current: {interest,
//   driveS, driveM, stops, line?}}

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const okLL = (p) => p && num(p.lat) != null && num(p.lon) != null && Math.abs(+p.lat) <= 90 && Math.abs(+p.lon) <= 180;
const okPair = (c) => Array.isArray(c) && c.length >= 2 && num(c[0]) != null && num(c[1]) != null;
const str = (x, max = 2000) => (x == null ? '' : String(x).slice(0, max));

/**
 * The route choices are the file's alternatives in its order (each with its own label and one-line rule; more
 * may come), then the live tour. Known keys keep a familiar colour and a fallback label; any other key takes
 * the next colour of the palette.
 */
export const CHOICES = [
  { key: 'interesting', label: 'Most interesting', color: '#eb6e19' },
  { key: 'interestingSlack', label: 'Interesting, start slack', color: '#a8431b' },
  { key: 'interestingOnTheWay', label: 'Interesting, on the way', color: '#d4a017' },
  { key: 'balanced', label: 'Balanced', color: '#2e86de' },
  { key: 'direct', label: 'Most direct', color: '#27ae60' },
  { key: 'current', label: 'Live tour now', color: '#9b59b6' },
];
const CHOICE = Object.fromEntries(CHOICES.map((c) => [c.key, c]));
const PALETTE = ['#16a085', '#c0392b', '#2c3e50', '#e84393', '#6c5ce7', '#00a8ff', '#8e6e53', '#7f8c8d'];
const KEY_RE = /^[A-Za-z0-9_-]{1,40}$/;

/** Only an http(s) link is shown as one. */
export function safeUrl(u) {
  try {
    const x = new URL(String(u));
    return x.protocol === 'https:' || x.protocol === 'http:' ? x.href : null;
  } catch {
    return null;
  }
}

function candidateOf(c, i) {
  return {
    id: str(c.id ?? `c${i}`, 200), name: str(c.name || c.id || `#${i + 1}`, 300), lat: +c.lat, lon: +c.lon, kind: str(c.kind, 120),
    source: str(c.source, 80), sourceUrl: safeUrl(c.sourceUrl), blurb: str(c.blurb, 1500), why: str(c.why, 1500),
    sitelinks: num(c.sitelinks), atlasObscura: !!c.atlasObscura, relevance: num(c.relevance), notability: num(c.notability),
    score: num(c.score), freeRank: num(c.freeRank), grade: c.grade == null ? '' : str(c.grade, 20), rank: num(c.rank),
    parts: c.parts && typeof c.parts === 'object' ? c.parts : null, detourM: num(c.detourM), oneOfAKind: c.oneOfAKind == null ? null : !!c.oneOfAKind,
    heritage: !!c.heritage, group: str(c.group, 60), osm: osmText(c.osm),
    alsoIn: (Array.isArray(c.alsoIn) ? c.alsoIn : []).map((x) => ({ source: str(x?.source, 60), url: safeUrl(x?.url) })).filter((x) => x.url).slice(0, 6),
  };
}

/** An OSM tag map as one short line ("cuisine mexican · brand —"), or ''. */
function osmText(o) {
  if (!o || typeof o !== 'object') return '';
  return Object.entries(o).filter(([, v]) => v != null && v !== '' && typeof v !== 'object').slice(0, 8).map(([k, v]) => `${k} ${str(v, 60)}`).join(' · ');
}

const SLACK_KEYS = ['letInBySlack']; // worker2's routes.json: the stop the start slack let in

function stopOf(s, i, byId, reach = null) {
  const c = byId.get(String(s.id)) || null;
  const r = reach?.get(String(s.id)) || null;
  const lat = okLL(s) ? +s.lat : c?.lat;
  const lon = okLL(s) ? +s.lon : c?.lon;
  return {
    id: s.id == null ? `s${i}` : String(s.id), name: str(s.name || c?.name || s.id || `Stop ${i + 1}`, 300), lat, lon,
    score: num(s.score) ?? c?.score ?? null, grade: s.grade != null ? str(s.grade, 20) : c?.grade || '',
    addedS: num(s.addedS), toBS: num(s.toBS), candidate: c, interest: num(s.interest), kind: str(s.kind || c?.kind, 120), group: str(s.group, 60),
    approach: str(r?.approach, 20), spurM: num(r?.spurM), reachM: num(r?.reachM), slack: SLACK_KEYS.some((k) => !!s[k]),
    matched: s.matched == null ? null : !!s.matched,
  };
}

/** An array that Firestore may hold as {items: [...]} (contract 1.1: no arrays inside arrays). */
export const listOf = (x) => (Array.isArray(x) ? x : x && typeof x === 'object' && Array.isArray(x.items) ? x.items : []);

/**
 * A line or outline as [[lon, lat], ...] from either shape: the bucket files' [[lon, lat]] or a request document's
 * [{lat, lon}] (contract 1.1, as route.line), or either wrapped as {items: [...]}.
 */
export function lineOf(line) {
  return listOf(line).map((p) => (Array.isArray(p) ? p : p && typeof p === 'object' && 'lat' in p ? [p.lon, p.lat] : listOf(p)))
    .filter(okPair).map(([x, y]) => [+x, +y]);
}

/**
 * The case as the page shows it: {id, mode, prompt, from, to, area, plan, candidates, byId, maxScore,
 * directS, directM, choices: [{key, label, color, budget, driveS, driveM, interest, stops, line, estimates,
 * live}]}. Missing or malformed parts are left out, never thrown on: a half-written run still shows what
 * it has. routes may be null (candidates only).
 */
export function caseOf(cands, routes) {
  const C = cands || {};
  const candidates = (Array.isArray(C.candidates) ? C.candidates : []).filter(okLL).map(candidateOf);
  const byId = new Map(candidates.map((c) => [c.id, c]));
  const scores = candidates.map((c) => c.score).filter((x) => x != null);
  const R = routes || {};
  const choices = [];
  const used = new Set();
  let pal = 0;
  for (const a of Array.isArray(R.alternatives) ? R.alternatives : []) {
    if (!a || typeof a !== 'object') continue;
    const key = KEY_RE.test(String(a.key ?? '')) && a.key !== 'current' ? String(a.key) : `alt${choices.length + 1}`;
    if (choices.some((c) => c.key === key)) continue;
    const known = CHOICE[key];
    let color = known && !used.has(known.color) ? known.color : PALETTE[pal++ % PALETTE.length];
    while (used.has(color) && pal < PALETTE.length * 2) color = PALETTE[pal++ % PALETTE.length];
    used.add(color);
    const reach = new Map((Array.isArray(a.reach) ? a.reach : []).filter((x) => x?.id != null).map((x) => [String(x.id), x]));
    choices.push({ key, label: str(a.label, 60) || known?.label || key, rule: str(a.rule, 300), note: str(a.note, 400), color, budget: num(a.budget), driveS: num(a.driveS), driveM: num(a.driveM),
      lineS: num(a.lineS), lineM: num(a.lineM), startSlackS: num(a.startSlackS), sameAs: a.sameAs ? str(a.sameAs, 40) : null,
      excludedByMonotone: a.excludedByMonotone ?? null,
      interest: num(a.interest), stops: (Array.isArray(a.stops) ? a.stops : []).map((s, i) => stopOf(s, i, byId, reach)).filter(okLL),
      line: lineOf(a.line), estimates: a.estimates && typeof a.estimates === 'object' ? a.estimates : null, live: false });
  }
  // An alternative the same as another is said, not drawn twice: it shows (draws) the other's line and stops.
  for (const ch of choices) {
    const t = ch.sameAs ? choices.find((x) => x.key === ch.sameAs && !x.sameAs) : null;
    if (!t) ch.sameAs = null;
    ch.drawKey = t ? t.key : ch.key;
    if (t) {
      ch.sameLabel = t.label;
      if (!ch.stops.length) ch.stops = t.stops;
    }
  }
  // The live tour's stops: routes.current, else the candidates file's currentStops (names and places only).
  const cur = R.current && typeof R.current === 'object' ? R.current : null;
  const curStops = Array.isArray(cur?.stops) ? cur.stops : Array.isArray(C.currentStops) ? C.currentStops : [];
  if (cur || curStops.length) {
    choices.push({ ...CHOICE.current, drawKey: 'current', sameAs: null, rule: str(cur?.rule, 300) || 'the stops the live tour has today', budget: null, driveS: num(cur?.driveS), driveM: num(cur?.driveM), interest: num(cur?.interest),
      lineS: num(cur?.lineS), lineM: num(cur?.lineM), detour: num(cur?.detour), monotone: cur?.monotone == null ? null : !!cur.monotone,
      stops: curStops.map((s, i) => stopOf(s, i, byId)).filter(okLL), line: lineOf(cur?.line), estimates: cur?.estimates && typeof cur.estimates === 'object' ? cur.estimates : null, live: true });
  }
  const end = (p) => (okLL(p) ? { lat: +p.lat, lon: +p.lon, label: str(p.label || p.name, 300) } : null);
  return {
    id: str(C.case || R.case, 80), mode: str(C.mode, 40), prompt: str(C.prompt, 600), from: end(C.from), to: end(C.to),
    area: { factor: num(C.area?.factor), outline: lineOf(C.area?.outline) }, plan: C.plan && typeof C.plan === 'object' ? C.plan : null, planView: planView(C.plan),
    candidates, byId, maxScore: scores.length ? Math.max(...scores) : null, minScore: scores.length ? Math.min(...scores) : null,
    directS: num(R.directS), directM: num(R.directM), choices,
    droppedLines: (Array.isArray(R.droppedLines) ? R.droppedLines : []).map((x) => ({ id: str(x?.id, 200), name: str(x?.name || x?.id, 200), kind: str(x?.kind, 80) })).slice(0, 500),
    routing: { times: str(R.times, 200), timesAbout: R.timesAbout && typeof R.timesAbout === 'object' ? R.timesAbout : null,
      rules: R.rules && typeof R.rules === 'object' ? R.rules : null, pool: num(R.pool), spacingM: num(R.spacingM), searchS: num(R.searchS) },
    sources: C.sources && typeof C.sources === 'object' ? C.sources : null, grading: C.grading && typeof C.grading === 'object' ? C.grading : null,
    spend: C.spend && typeof C.spend === 'object' ? C.spend : null, made: str(C.made, 40),
    moves: freeMoves(candidates, C.freeTop),
  };
}

/**
 * What the paid grading moved in the top: the free top (freeTop, its ids) against the graded top of the same
 * size by rank. {n, kept, entered: [candidates now in the top, not in the free one], left: [the free top's
 * candidates now out]}; null without freeTop.
 */
export function freeMoves(candidates, freeTop) {
  if (!Array.isArray(freeTop) || !freeTop.length) return null;
  const n = freeTop.length;
  const free = new Set(freeTop.map(String));
  const byId = new Map(candidates.map((c) => [c.id, c]));
  const top = candidates.filter((c) => c.rank != null).sort((a, b) => a.rank - b.rank).slice(0, n);
  const topIds = new Set(top.map((c) => c.id));
  return { n, kept: top.filter((c) => free.has(c.id)).length, entered: top.filter((c) => !free.has(c.id)),
    left: [...free].filter((id) => !topIds.has(id)).map((id) => byId.get(id) || { id, name: id }) };
}

/**
 * The plan as the page shows it: {criteria: [{text, judgedBy, unjudged}], unjudged (how many nothing could
 * judge), stopsWanted, fame: [{label, value}] (the plan's fame / notability weighting, whatever its keys),
 * other: [{label, value}] (the rest)}. null without a plan.
 */
export function planView(plan) {
  if (!plan || typeof plan !== 'object') return null;
  // The dry run names a criterion "asks" and may list several judges, or a partial one (judgedByParallel, note).
  const listed = new Set((Array.isArray(plan.unjudged) ? plan.unjudged : []).map((x) => String(x).toLowerCase()));
  const criteria = (Array.isArray(plan.criteria) ? plan.criteria : []).map((c) => (typeof c === 'string' ? { text: c } : c || {}))
    .map((c) => ({ ...c, text: c.text ?? c.asks })).filter((c) => c.text).map((c) => {
      const raw = Array.isArray(c.judgedBy) ? c.judgedBy.filter(Boolean).join(', ') : c.judgedBy;
      const by = raw == null || String(raw).trim() === '' ? null : str(raw, 200);
      const text = str(c.text, 300);
      const unjudged = !by || listed.has(text.toLowerCase());
      return { text, judgedBy: unjudged ? (c.note ? str(c.note, 300) : null) : by, unjudged, partly: !!c.judgedByParallel };
    });
  const fameKey = (k) => /fame|notab|sitelink|popular|weight/i.test(k);
  const rest = Object.fromEntries(Object.entries(plan).filter(([k]) => !['criteria', 'stopsWanted', 'prompt', 'unjudged', 'kindsNeeded'].includes(k)));
  const keys = Object.keys(rest).slice(0, 30);
  const lines = estimateLines(rest).map((x, i) => ({ ...x, key: keys[i] })).filter((x) => x.value !== '');
  return { criteria, unjudged: criteria.filter((c) => c.unjudged).length, stopsWanted: num(plan.stopsWanted),
    fame: lines.filter((x) => fameKey(x.key)).map(({ label, value }) => ({ label, value })),
    other: lines.filter((x) => !fameKey(x.key)).map(({ label, value }) => ({ label, value })) };
}

/** A candidate's score as 0..1 within the case (the dot's size and shade); 0.5 when there is no spread. */
export function scoreShare(score, min, max) {
  if (score == null || min == null || max == null) return 0;
  if (!(max > min)) return 0.5;
  return Math.max(0, Math.min(1, (score - min) / (max - min)));
}

/** "1 h 12 min", "18 min", "45 s"; '' for none. */
export function fmtDur(s) {
  const x = num(s);
  if (x == null) return '';
  const a = Math.abs(x);
  if (a < 90) return `${Math.round(x)} s`;
  const m = Math.round(a / 60);
  const t = m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}`;
  return x < 0 ? `−${t}` : t;
}

/** "12.4 km", "850 m"; '' for none. */
export function fmtLen(m) {
  const x = num(m);
  if (x == null) return '';
  return Math.abs(x) >= 1000 ? `${(x / 1000).toFixed(Math.abs(x) >= 100000 ? 0 : 1)} km` : `${Math.round(x)} m`;
}

/** A number for the page: up to 2 decimals for small ones, grouped thousands for large. */
export function fmtNum(x) {
  const v = num(x);
  if (v == null) return '';
  if (Math.abs(v) >= 1000) return Math.round(v).toLocaleString('en-US');
  return String(Math.round(v * 100) / 100);
}

/**
 * The totals line of a choice against the direct drive: {time, length, vsTime, vsLength, ratio}. vsTime e.g.
 * "+18 min (1.26× direct)"; '' parts where a figure is missing.
 */
export function totalsOf(choice, { directS, directM }) {
  const t = choice?.driveS;
  const m = choice?.driveM;
  const out = { time: fmtDur(t), length: fmtLen(m), vsTime: '', vsLength: '', ratio: null };
  if (t != null && directS > 0) {
    out.ratio = Math.round((t / directS) * 100) / 100;
    const d = t - directS;
    out.vsTime = `${d >= 0 ? '+' : ''}${fmtDur(d) || '0 s'} (${out.ratio.toFixed(2)}× direct)`;
  }
  if (m != null && directM > 0) {
    const d = m - directM;
    out.vsLength = `${d >= 0 ? '+' : '−'}${fmtLen(Math.abs(d))}`;
  }
  return out;
}

/** The estimates map as display lines [{label, value}] (numbers formatted, nested objects as key=value). */
export function estimateLines(est) {
  if (!est || typeof est !== 'object') return [];
  const val = (v) => {
    if (v == null) return '';
    if (typeof v === 'number') return fmtNum(v);
    if (typeof v === 'boolean') return v ? 'yes' : 'no';
    if (Array.isArray(v)) return v.map(val).join(', ');
    if (typeof v === 'object') return Object.entries(v).map(([k, x]) => `${k} ${val(x)}`).join(' · ');
    return str(v, 300);
  };
  const label = (k) => String(k).replace(/([a-z])([A-Z])/g, (_, x, y) => `${x} ${y.toLowerCase()}`).replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
  return Object.entries(est).slice(0, 30).map(([k, v]) => ({ label: label(k), value: val(v) }));
}

/** Cases that share A and B (the LA pair: no prompt and Atlas Obscura) flip on the same view. */
export function pairsOf(index) {
  const key = (e) => (okLL(e?.from) && okLL(e?.to) ? `${(+e.from.lat).toFixed(3)},${(+e.from.lon).toFixed(3)}>${(+e.to.lat).toFixed(3)},${(+e.to.lon).toFixed(3)}` : null);
  const groups = new Map();
  for (const e of index || []) {
    const k = key(e);
    if (!k) continue;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(e.case);
  }
  const out = new Map();
  for (const g of groups.values()) if (g.length > 1) for (const c of g) out.set(c, g.filter((x) => x !== c));
  return out;
}

/** The index of cases (seedlab/index.json): [{case, label, mode, prompt, from, to, updatedAt}]. */
export function indexOf(doc) {
  const list = Array.isArray(doc?.cases) ? doc.cases : Array.isArray(doc) ? doc : [];
  return list.filter((e) => e && e.case && /^[a-z0-9][a-z0-9._-]{0,79}$/i.test(String(e.case))).map((e) => ({
    case: String(e.case), label: str(e.label || e.case, 120), mode: str(e.mode, 40), prompt: str(e.prompt, 300),
    from: okLL(e.from) ? { lat: +e.from.lat, lon: +e.from.lon, label: str(e.from.label, 200) } : null,
    to: okLL(e.to) ? { lat: +e.to.lat, lon: +e.to.lon, label: str(e.to.label, 200) } : null, updatedAt: str(e.updatedAt, 40),
  }));
}

/** The case named by the URL: ?seedlab=<case> or #seedlab/<case>; '' when none is named. */
export function caseFromUrl(search, hash) {
  const h = String(hash || '').replace(/^#/, '');
  if (h.startsWith('seedlab/')) return decodeURIComponent(h.slice(8));
  const q = new URLSearchParams(String(search || '')).get('seedlab');
  return q && q !== '1' ? q : '';
}

/** A short name for a case's prompt (the flip buttons): "no prompt" or the prompt cut to n characters. */
export function promptShort(e, n = 26) {
  const p = e?.prompt || '';
  return p ? (p.length > n ? `${p.slice(0, n).trimEnd()}…` : p) : 'no prompt';
}

/** A case label for the switcher: "LA · no prompt", "LA · Atlas Obscura…". */
export function caseLabel(e) {
  if (!e) return '';
  if (e.label && e.label !== e.case) return e.label;
  const ends = e.from?.label && e.to?.label ? `${e.from.label.split(',')[0]} → ${e.to.label.split(',')[0]}` : e.case;
  return `${ends} · ${e.prompt ? `“${e.prompt.length > 40 ? `${e.prompt.slice(0, 40)}…` : e.prompt}”` : 'no prompt'}`;
}
