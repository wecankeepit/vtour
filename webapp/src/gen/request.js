// What the web app writes to a tourRequests/{id} document (docs/VTOUR-GENERATE.md, contract v1): the
// new request, "ask again", Go, an approval, "continue without" and cancel. Pure, and strict: every
// value is checked (lengths, ranges, types) before it is written, and nothing is an array of arrays
// (Firestore rejects those). The PC writes everything else.

export const CONTRACT_V = 1;
export const PROMPT_MAX = 2000;
export const PLACE_MAX = 200;
export const STOPS_MAX = 12;
export const STOPS_DEFAULT = 5;
export const MODES = ['walk', 'ride'];
export const PAID = ['clips', 'drone'];
export const USD_MAX = 500; // an approval above this is refused (the estimates are a few dollars)
// The stop ranker (worker3's runner): 'grades' = the graded one with reasons (a few cents a request,
// capped on the PC; the app's default since the owner's yes, 2026-11-18); 'minilm' = the free standard
// one. The app always writes one of the two, so a request means the same under any runner default.
export const RANKERS = ['grades', 'minilm'];

export class RequestError extends Error {}

import { SV_KEYS, reviewTotals, CRUISE_MIN, CRUISE_MAX } from './review.js';
import { validLang } from '../lang.js';

/** The viewer's language for the request (BCP 47; the PC writes titles in it): a valid tag, else "en". */
export const langField = (x) => (validLang(x) ? x : 'en');

const fail = (msg) => {
  throw new RequestError(msg);
};
const clean = (s) => String(s ?? '').replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '').trim();

/** A place as typed or picked: {text, lat?, lon?} (lat/lon only together, and only when in range). */
export function place(p, label) {
  const text = clean(p?.text);
  if (!text) fail(`${label}: type a place or pick one on the map`);
  if (text.length > PLACE_MAX) fail(`${label}: at most ${PLACE_MAX} characters`);
  const out = { text };
  const has = p?.lat != null || p?.lon != null;
  if (has) {
    const lat = +p.lat;
    const lon = +p.lon;
    if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) fail(`${label}: a bad position`);
    out.lat = +lat.toFixed(7);
    out.lon = +lon.toFixed(7);
  }
  return out;
}

export function prompt(text) {
  const t = clean(text).replace(/\r\n?/g, '\n');
  if (t.length > PROMPT_MAX) fail(`The prompt is ${t.length} characters; at most ${PROMPT_MAX}`);
  return t;
}

export function stopCount(n) {
  const k = Number(n);
  if (!Number.isInteger(k) || k < 0 || k > STOPS_MAX) fail(`Stops: a whole number from 0 to ${STOPS_MAX}`);
  return k;
}

export function mode(m) {
  if (!MODES.includes(m)) fail('Mode: walk or ride');
  return m;
}

const nowIso = (now) => new Date(now ?? Date.now()).toISOString();

/** The document for a new request, sent to the PC at once (status candidates_requested). */
export function newRequest(form, now) {
  const from = place(form.from, 'From');
  const to = place(form.to, 'To');
  if (from.lat != null && to.lat != null && from.lat === to.lat && from.lon === to.lon) fail('From and To are the same place');
  const t = nowIso(now);
  return {
    v: CONTRACT_V,
    createdAt: t,
    updatedAt: t,
    from,
    to,
    mode: mode(form.mode),
    prompt: prompt(form.prompt),
    stopCount: stopCount(form.stopCount ?? STOPS_DEFAULT),
    status: 'candidates_requested',
    cancel: false,
    ranker: rankerField(form.ranker),
    lang: langField(form.lang),
  };
}

/**
 * The ranker field, on a new request and on "ask again" alike: 'minilm' only when Standard is chosen;
 * otherwise (Graded, the default, or nothing chosen) 'grades', written explicitly: right whether the
 * runner's own default is still the free ranker or already grades.
 */
export function rankerField(choice) {
  return choice === 'standard' || choice === 'minilm' ? 'minilm' : 'grades';
}

/** "Ask again": the edited prompt, count (and mode or ends, if changed), back to candidates_requested. */
export function askAgain(form, now) {
  const patch = { prompt: prompt(form.prompt), stopCount: stopCount(form.stopCount), status: 'candidates_requested', updatedAt: nowIso(now) };
  if (form.mode != null) patch.mode = mode(form.mode);
  if (form.from) patch.from = place(form.from, 'From');
  if (form.to) patch.to = place(form.to, 'To');
  patch.ranker = rankerField(form.ranker);
  patch.lang = langField(form.lang);
  return patch;
}

function stopIds(candidates, ticked) {
  const ids = new Set(ticked);
  const known = new Set((candidates || []).map((c) => c.id));
  for (const id of ids) if (!known.has(id)) fail(`Unknown stop ${String(id).slice(0, 40)}`);
  const selectedStopIds = (candidates || []).filter((c) => ids.has(c.id)).sort((a, b) => (a.s ?? 0) - (b.s ?? 0)).map((c) => String(c.id));
  if (selectedStopIds.length > 50) fail('At most 50 stops');
  return selectedStopIds;
}

/** Review tour: the ticked candidates in route order (by s), and review_requested: the PC answers with
 * what the tour would cost and take (review, review_ready). Nothing runs yet. */
export function reviewTour(candidates, ticked, now) {
  return { selectedStopIds: stopIds(candidates, ticked), status: 'review_requested', updatedAt: nowIso(now) };
}

/** Go without a review (an old request, or a runner that does not answer review): the ticked stops and
 * go_requested. A Ride (mode "ride") states the drone-led default in its options (the owner, 2026-11-21: Stops
 * only with the drone, no clips; a Go without options is a full tour to the runner, as it was before options
 * existed); a Walk sends none, as before. */
export function go(candidates, ticked, now, mode = null) {
  return { selectedStopIds: stopIds(candidates, ticked), status: 'go_requested', updatedAt: nowIso(now),
    ...(mode === 'ride' ? { options: { streetview: 'stops', clips: false, drone: true } } : {}) };
}

/**
 * Start tour after the review: go_requested with options {streetview: "full" | "sparse", clips, drone,
 * droneCruiseMps?}. Strict: the shape is checked, clips only with Full, a drone speed (3..25 m/s) only
 * with the drone on, and (given the review) the Street View choice must be inside this month's free
 * allowance and the speed one the review offers (the default speed is not written).
 */
export function start(options, review, now) {
  const o = options || {};
  if (!SV_KEYS.includes(o.streetview)) fail('Choose Full, Sparse or Stops only');
  if (typeof o.clips !== 'boolean' || typeof o.drone !== 'boolean') fail('Clips and the drone are on or off');
  if (o.clips && o.streetview !== 'full') fail('Clips only with Full Street View');
  if (o.streetview === 'stops' && !o.drone) fail('Stops only needs the drone film');
  const speed = o.droneCruiseMps;
  if (speed != null) {
    if (typeof speed !== 'number' || !Number.isFinite(speed) || speed < CRUISE_MIN || speed > CRUISE_MAX) fail(`A drone speed is ${CRUISE_MIN} to ${CRUISE_MAX} m/s`);
    if (!o.drone) fail('A drone speed only with the drone on');
  }
  let out = { streetview: o.streetview, clips: o.clips, drone: o.drone, ...(speed != null ? { droneCruiseMps: speed } : {}) };
  if (review) {
    const t = reviewTotals(review, o);
    if (!t.valid) fail(t.why);
    if (t.options.clips !== o.clips || t.options.drone !== o.drone) fail('That choice is not offered for this tour');
    if (speed != null && t.options.droneCruiseMps == null && review?.drone?.cruiseChoices?.some?.((c) => +c.cruiseMps === speed && c.default)) {
      out = { streetview: o.streetview, clips: o.clips, drone: o.drone }; // the default speed: not written
    } else if (speed != null && t.options.droneCruiseMps !== speed) fail('That drone speed is not offered for this tour');
  }
  return { status: 'go_requested', options: out, updatedAt: nowIso(now) };
}

/** Approve a paid stage's amount: approvals.<clips|drone>Usd (only ever from a person's press). */
export function approve(stage, usd, now) {
  if (!PAID.includes(stage)) fail(`Nothing to approve for ${stage}`);
  const v = Number(usd);
  if (!Number.isFinite(v) || v <= 0 || v > USD_MAX) fail(`An approval is between $0 and $${USD_MAX}`);
  return { [`approvals.${stage}Usd`]: Math.round(v * 100) / 100, updatedAt: nowIso(now) };
}

/** Continue without a paid stage: skipStages gets it (the tour is made without clips or the drone). */
export function skip(stage, current = [], now) {
  if (!PAID.includes(stage)) fail(`${stage} cannot be skipped`);
  return { skipStages: [...new Set([...(current || []).filter((x) => PAID.includes(x)), stage])], updatedAt: nowIso(now) };
}

export function cancel(now) {
  return { cancel: true, updatedAt: nowIso(now) };
}

/** Resume a cancelled request: resume_requested, and the cancel flag cleared. The PC keeps the stages
 * already done (route, stops, rail, narration) and returns the request to the review (or to the stop
 * list, if it was cancelled before the stops were chosen). Nothing is charged by pressing it. */
export function resume(now) {
  return { status: 'resume_requested', cancel: false, updatedAt: nowIso(now) };
}
