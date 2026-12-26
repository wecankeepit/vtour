// The wizard's stop step under area-first seeding (the owner, 2026-11-25: area-first replaces the corridor
// method; the stop count is the target the route must hit). Pure: what the step shows when a request's
// candidates come with request.seed, and the write it makes. The corridor flow (no request.seed) is untouched.
//
// The request: docs/VTOUR-GENERATE.md, "Area-first stop candidates in the request" (worker3, contract version 1):
//   seed: {mode: "area", plan: {description, prompt, criteria: [{asks, judgedBy | null, judgedByParallel?, note?}],
//     filters: [{asks, as}], unjudged, warning, stopsWanted, stopsWantedWhy, position, positionWhy, ...},
//     area: {directRoadM, directSeconds, outline, ...}, sources, lookups, spend: {geminiUsd, parallelUsd},
//     noGradeValue, warnings: [every stage skipped or cut short], files}
//   candidates: the corridor row (id, title, lat, lon, s, offRouteM, kind, source, sourceUrl, blurb, score, why,
//     selected, alsoIn, titleOriginal) plus rank, order, grade, judgedOn, notJudgedOn, cappedAt, parts,
//     evidence: [{url | null, site, title, kind}], parallel: {priceLevel, rating}, citedBy, webNamed
//   alternatives: [{key, label, rule, stops: [ids in drive order], driveS, driveM, interest, line, estimates,
//     note}], defaultKey
// The write (Review tour): selectedStopIds and selectedAlternative (the alternative's key, or "custom" after a
// hand change), status review_requested. An alternative chosen untouched keeps ITS order (what was costed); a
// hand change falls back to the wizard's own order, by s along the direct route (the manager, 2026-11-25).

import { caseOf, lineOf, listOf } from '../seed/model.js';

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const str = (x, max = 2000) => (x == null ? '' : String(x).slice(0, max));
const okLL = (p) => p && num(p.lat) != null && num(p.lon) != null;
export const CUSTOM = 'custom';
export const MAX_STOPS = 50;
const POSITION = { start: 'toward the start', middle: 'around the middle', end: 'toward the end' };

/**
 * Whether the request's stops come from area-first seeding: seed.mode "area" (contract 1.1; a seed without a mode,
 * the dry run's, counts). A failed area stage falls back to corridor stops with seed.mode "corridor": the corridor
 * step then, its note saying why.
 */
export const isAreaFirst = (req) => !!req?.seed && typeof req.seed === 'object' && (req.seed.mode ?? 'area') === 'area';

const textOf = (x) => (x == null ? '' : Array.isArray(x) ? x.filter(Boolean).map(String).join(', ') : String(x));
const usd = (x) => (num(x) == null ? '' : +x === 0 ? '$0' : `$${(+x).toFixed(+x < 0.1 ? 3 : 2)}`);

/**
 * The plan as the step shows it: {readAs, prompt, criteria: [{text, judgedBy, partly, note, unjudged}],
 * unjudged, filters: [{asks, as}], planWarning, stageWarnings, implied: {n, why} | null, position: {where,
 * text, why} | null, costs}. A criterion counts as unjudged when nothing judged it or the plan lists it as
 * unjudged (a partial judge, Parallel for some places, is its note). seed.plan per the contract; a seed without
 * a plan is read as the plan itself (the dry run's files).
 */
export function seedPlan(seed) {
  const S = seed && typeof seed === 'object' ? seed : {};
  const P = S.plan && typeof S.plan === 'object' ? S.plan : S;
  const listed = new Set((Array.isArray(P.unjudged) ? P.unjudged : []).map((x) => String(x).toLowerCase()));
  const criteria = (Array.isArray(P.criteria) ? P.criteria : []).map((c) => (typeof c === 'string' ? { asks: c } : c || {}))
    .map((c) => {
      const text = str(c.asks ?? c.text, 300);
      const by = textOf(c.judgedBy).trim();
      const partly = textOf(c.judgedByParallel).trim();
      // Three states: judged; judged for some places (a partial judge, e.g. Parallel's price level for 69); not judged.
      const state = by && !listed.has(text.toLowerCase()) ? 'judged' : partly || num(c.parallelPlaces) > 0 ? 'partly' : 'unjudged';
      return { text, judgedBy: by, partly, note: str(c.note, 400), state, unjudged: state !== 'judged',
        some: num(c.parallelPlaces ?? c.judgedPlaces), of: num(c.ofPlaces ?? c.places ?? c.totalPlaces), line: '' };
    }).filter((c) => c.text);
  for (const u of listed) if (!criteria.some((c) => c.text.toLowerCase() === u)) criteria.push({ text: u, judgedBy: '', partly: '', note: '', state: 'unjudged', unjudged: true, some: null, of: null, line: '' });
  for (const c of criteria) c.line = criterionLine(c);
  const n = num(P.stopsWanted);
  const where = POSITION[P.position] ? P.position : null;
  const L = S.lookups && typeof S.lookups === 'object' ? S.lookups : null;
  const sp = S.spend && typeof S.spend === 'object' ? S.spend : null;
  const costs = [
    L ? `lookups by ${str(L.provider, 40) || 'none'}${num(L.searches) != null ? `, ${L.searches} searches` : ''}${num(L.cached) != null ? `, ${L.cached} from the cache` : ''}${num(L.usd) != null ? `, ${usd(L.usd)}` : ''}${L.stoppedBy ? `, stopped by ${str(L.stoppedBy, 80)}` : ''}` : '',
    sp && (num(sp.geminiUsd) != null || num(sp.parallelUsd) != null) ? `spent on this request: grading ${usd(sp.geminiUsd) || '$0'}, Parallel ${usd(sp.parallelUsd) || '$0'}` : '',
  ].filter(Boolean).join(' · ');
  return {
    readAs: str(P.description || S.readAs, 600), prompt: str(P.prompt ?? S.prompt, 600), criteria,
    unjudged: criteria.filter((c) => c.unjudged).map((c) => c.text),
    filters: (Array.isArray(P.filters) ? P.filters : []).map((f) => ({ asks: str(f?.asks, 200), as: str(f?.as, 300) })).filter((f) => f.asks || f.as),
    planWarning: str(P.warning, 1500),
    stageWarnings: (Array.isArray(S.warnings) ? S.warnings : []).map((w) => str(w, 600)).filter(Boolean),
    implied: n != null && n > 0 ? { n, why: str(P.stopsWantedWhy, 200) } : null,
    position: where ? { where, text: POSITION[where], why: str(P.positionWhy, 200) } : null,
    costs,
  };
}

/**
 * A criterion's line: "judged by …"; "Judged for 69 of 254 places by the price level from Parallel Places; not
 * judged for the rest" (or "for 69 places" without the total); "Not judged: nothing we hold states this".
 */
export function criterionLine(c) {
  if (c.state === 'judged') return `judged by ${c.judgedBy}`;
  if (c.state === 'partly') {
    const by = c.partly ? ` by the ${c.partly.replace(/^the /i, '')}` : '';
    const count = c.some != null ? `${c.some}${c.of != null ? ` of ${c.of}` : ''} places` : 'some places';
    return `Judged for ${count}${by}; not judged for the rest`;
  }
  return 'Not judged: nothing we hold states this';
}

/**
 * An alternative's estimates as one plain line a requester can weigh, as the review says costs: "About 104 min of
 * drone film (about $5.65 of AirGPU) · about 2,600 Street View loads". Rates and internal counts left out.
 */
export function estimatesPlain(est) {
  if (!est || typeof est !== 'object') return '';
  const min = num(est.droneMin);
  const usd2 = num(est.airgpuUsd);
  const loads = num(est.streetViewLoads);
  const round = (x) => (x >= 1000 ? Math.round(x / 100) * 100 : x >= 100 ? Math.round(x / 10) * 10 : Math.round(x));
  const parts = [
    min != null ? `about ${Math.round(min)} min of drone film${usd2 != null ? ` (about $${usd2.toFixed(2)} of AirGPU)` : ''}` : usd2 != null ? `about $${usd2.toFixed(2)} of AirGPU` : '',
    loads != null ? `about ${round(loads).toLocaleString('en-US')} Street View loads` : '',
  ].filter(Boolean);
  const t = parts.join(' · ');
  return t ? t[0].toUpperCase() + t.slice(1) : '';
}

/** A candidate's evidence links ({label, url}, http(s) only, at most 6): its source, then evidence[] with a url. */
function evidenceOf(c) {
  const ok = (u) => { try { const x = new URL(String(u)); return ['http:', 'https:'].includes(x.protocol) ? x.href : null; } catch { return null; } };
  const raw = [...(c.sourceUrl ? [{ label: c.source || 'source', url: c.sourceUrl }] : []),
    ...(Array.isArray(c.evidence) ? c.evidence.map((e) => ({ label: e?.site || e?.title || e?.label, url: e?.url })) : [])];
  const seen = new Set();
  return raw.map((e) => ({ label: str(e.label || 'link', 60), url: ok(e.url) })).filter((e) => e.url && !seen.has(e.url) && seen.add(e.url)).slice(0, 6);
}

/** Parallel's facts on a row, as one line ("price level 1 of 4 · rating excellent"), or ''. */
function parallelText(p) {
  if (!p || typeof p !== 'object') return '';
  return [num(p.priceLevel) != null ? `price level ${p.priceLevel} of 4` : '', p.rating ? `rating ${str(p.rating, 30)}` : ''].filter(Boolean).join(' · ');
}

/** The candidates as the step lists them (the request's order: by rank), placed ones only. */
export function seedCandidates(req) {
  return listOf(req?.candidates).filter(okLL).map((c, i) => ({
    id: String(c.id ?? `c${i}`), title: str(c.title || c.name || c.id || `#${i + 1}`, 300), titleOriginal: str(c.titleOriginal, 300),
    lat: +c.lat, lon: +c.lon, s: num(c.s), offRouteM: num(c.offRouteM), kind: str(c.kind, 80), grade: c.grade == null ? '' : str(c.grade, 8),
    cappedAt: c.cappedAt == null ? '' : str(c.cappedAt, 120), why: str(c.why, 1500), blurb: str(c.blurb, 800),
    judgedOn: (Array.isArray(c.judgedOn) ? c.judgedOn : []).map((x) => str(x, 80)), notJudgedOn: (Array.isArray(c.notJudgedOn) ? c.notJudgedOn : []).map((x) => str(x, 80)),
    evidence: evidenceOf(c), parallel: parallelText(c.parallel), citedBy: (Array.isArray(c.citedBy) ? c.citedBy : []).map((x) => str(x, 60)).slice(0, 8),
    score: num(c.score), rank: num(c.rank),
  }));
}

/**
 * The route choices: the seedlab model's case (the area, A and B, the candidates as dots, each alternative with
 * its stops by id and line, sameAs said once), the default key, list (the candidates as listed) and sById.
 */
export function seedCase(req) {
  const cands = seedCandidates(req);
  // Contract 1.1: lines and the outline as [{lat, lon}] (Firestore holds no arrays in arrays), any nested array as
  // {items: [...]}; read here into the seedlab model's [[lon, lat]].
  const alts = listOf(req?.alternatives).filter((a) => a && typeof a === 'object').map((a) => ({ ...a,
    stops: listOf(a.stops).map((s) => (s && typeof s === 'object' ? s : { id: String(s) })), line: lineOf(a.line) }));
  const S = req?.seed || {};
  const area = S.area && typeof S.area === 'object' ? { ...S.area, outline: lineOf(S.area.outline) } : {};
  const c = caseOf({
    from: req?.fromResolved?.lat != null ? req.fromResolved : req?.from, to: req?.toResolved?.lat != null ? req.toResolved : req?.to,
    prompt: req?.prompt, mode: req?.mode, area,
    candidates: cands.map((x) => ({ ...x, name: x.title, sourceUrl: x.evidence[0]?.url })),
  }, { alternatives: alts, directS: area.directSeconds ?? S.directS, directM: area.directRoadM ?? S.directM });
  const keys = c.choices.map((x) => x.key);
  const defaultKey = keys.includes(req?.defaultKey) ? req.defaultKey : keys.includes('interesting') ? 'interesting' : keys[0] ?? null;
  return { ...c, defaultKey, list: cands, sById: new Map(cands.map((x) => [x.id, x.s])) };
}

// --- the selection: an alternative's stops in its order; a hand change falls back to the order by s -------------

/** The selection after choosing an alternative: its stops in its (drive) order. */
export function chooseAlternative(c, key) {
  const ch = c.choices.find((x) => x.key === key);
  if (!ch) return { key: null, ids: [] };
  return { key, ids: ch.stops.map((s) => s.id) };
}

/** The selection to start from: the request's own (back from the review), else the default alternative. */
export function initialSelection(req, c) {
  const known = new Set(c.list.map((x) => x.id));
  const sel = (req?.selectedStopIds || []).map(String).filter((id) => known.has(id));
  if (['review_requested', 'review_ready'].includes(req?.status) && sel.length) {
    const k = req.selectedAlternative;
    return { key: k && k !== CUSTOM && c.choices.some((x) => x.key === k) ? k : CUSTOM, ids: sel };
  }
  return chooseAlternative(c, c.defaultKey);
}

/** Whether the stops differ from the chosen alternative's (changed by hand). */
export function isCustom(c, sel) {
  if (!sel.key || sel.key === CUSTOM) return true;
  const ch = c.choices.find((x) => x.key === sel.key);
  const a = ch ? ch.stops.map((s) => s.id) : [];
  return a.length !== sel.ids.length || a.some((id, i) => id !== sel.ids[i]);
}

/** Where along A→B a place lies (0 at A, 1 at B), by its projection on the straight line: s's stand-in. */
function along(c, p) {
  if (!c.from || !c.to || !p) return 0;
  const k = Math.cos((((c.from.lat + c.to.lat) / 2) * Math.PI) / 180);
  const bx = (c.to.lon - c.from.lon) * k;
  const by = c.to.lat - c.from.lat;
  const d2 = bx * bx + by * by || 1;
  return (((p.lon - c.from.lon) * k) * bx + (p.lat - c.from.lat) * by) / d2;
}

/** The wizard's own order: by s along the direct route (as tourd orders ticked stops at Go); without s, by A→B. */
export function byS(c, ids) {
  const key = (id) => {
    const s = c.sById?.get(id);
    return s != null ? s : along(c, c.byId.get(id)) * (c.directM || 1e6);
  };
  return [...ids].sort((a, b) => key(a) - key(b));
}

/** Add a stop by hand: the stops then in the wizard's order, by s. */
export function addStop(c, sel, id) {
  if (sel.ids.includes(id) || sel.ids.length >= MAX_STOPS || !c.byId.get(id)) return sel;
  return { key: sel.key, ids: byS(c, [...sel.ids, id]) };
}

/** Remove a stop by hand: the rest then in the wizard's order, by s. */
export function removeStop(c, sel, id) {
  return { key: sel.key, ids: byS(c, sel.ids.filter((x) => x !== id)) };
}

/** The selection as one more route choice for the map (numbered stops, no line until the review routes it). */
export function customChoice(c, sel) {
  return { key: CUSTOM, label: 'Your stops', rule: 'changed by hand: the route is worked out again at the review', color: '#e84393', drawKey: CUSTOM, sameAs: null,
    stops: sel.ids.map((id) => c.byId.get(id)).filter(Boolean).map((p) => ({ id: p.id, name: p.name, lat: p.lat, lon: p.lon, score: p.score, grade: p.grade, candidate: p })),
    line: [], estimates: null, live: false };
}

/**
 * The stop count line: the requester's target, and what the prompt implies when it says its own count
 * ("The prompt implies 1 stop (dinner)"). {target, implied, differs, offTarget, base (without the implied
 * count), text}.
 */
export function countLine(req, plan, sel) {
  const target = num(req?.stopCount);
  const n = sel.ids.length;
  const imp = plan.implied;
  const base = [`${n} stop${n === 1 ? '' : 's'} chosen`, target != null ? `your target ${target}` : ''].filter(Boolean).join(' · ');
  const text = imp ? `${base} · the prompt implies ${imp.n} stop${imp.n === 1 ? '' : 's'}${imp.why ? ` (${imp.why})` : ''}` : base;
  return { target, implied: imp, differs: !!imp && target != null && imp.n !== target, offTarget: target != null && n !== target, base, text };
}

/** Review tour under area-first: the chosen stops in their order, which alternative (or custom), review_requested. */
export function seedReviewPatch(c, sel, now = Date.now()) {
  const known = new Set(c.list.map((x) => x.id));
  const ids = [...new Set(sel.ids.map(String))];
  for (const id of ids) if (!known.has(id)) throw new Error(`Unknown stop ${id.slice(0, 40)}`);
  if (ids.length > MAX_STOPS) throw new Error(`At most ${MAX_STOPS} stops`);
  const key = isCustom(c, sel) ? CUSTOM : sel.key;
  return { selectedStopIds: ids, selectedAlternative: String(key).slice(0, 40), status: 'review_requested', updatedAt: new Date(now).toISOString() };
}
