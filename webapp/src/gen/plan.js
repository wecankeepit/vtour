// The review before Go (the owner, 2026-11-23): every question up front, one Go approves the whole tour, and
// nothing later asks for approval (only a hold the runner reports: a drone estimate past its stop, a flight
// held after a retry). Drone-first is the default; generated clips are an opt-in ticked before Go.
// Pure: the plan shown (stops, cost lines, the total to approve, the hours), and the writes (Go, remove a
// stop, release a hold).
//
// The runner's one-Go contract (worker3, approved by the manager 2026-11-23): review_ready's review keeps its
// keys plus
//   review.stops: [{id, title, titleOriginal?, kind, why, where, offRouteM, reachM, approach, s}]
//   review.plan: {drone: {usd, stopUsd, flightMin}, streetview: [{key, newLoads, withinFree, overUsd}],
//     videos: {capUsd}, grading: {spentUsd, capUsd}, clips: {usd, count, onlyWith, note},
//     inset?: {km, perKm, spacingM, panos, pools: [{pool, panos}], days, nextMonth, usd: 0, note, onlyWith: ['stops']},
//     totalUsd: {stops, sparse, full, fullWithClips}}
//   plan.inset (worker3's pipeline, main 1c241c4): the dense Street View inset of a drone-led tour, free pools
//   only, so in no total; captured after the tour is in the library, which gains it when it is done.
// Go: status go_requested, options (streetview 'stops', drone true, clips false unless ticked) and
//   approval: {v: 1, droneUsd, droneStopUsd, clipsUsd (0 unless ticked), totalUsd (the total shown),
//     removedStopIds, at: the server's time}.
// After Go: review_ready again with approvalExceeded {approvedUsd, newUsd} (ask again); waiting_for_flight;
// held with held.reason (a new Go with a new approval releases it); notes [...] on the request and on
// tours/<slug>.notes. An older runner (no review.plan) is read from today's review (src/gen/review.js).

import { svOf, cruiseOf, clipsAllowed, fmtUsd, droneOffered } from './review.js';
import { USD_MAX } from './request.js';
import { acceleratePatch } from './accelerate.js';

// approval.at is the server's time: this stands for it in a patch, and each store writes its own
// (Firestore's serverTimestamp(); the dev stores the time now). See resolveServerTime.
export const SERVER_TIME = '__vtour_server_time__';

/** A patch with SERVER_TIME replaced by value (one level of maps deep, as the approval needs). */
export function resolveServerTime(patch, value) {
  const fix = (v) => (v === SERVER_TIME ? value : v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, fix(x)])) : v);
  return fix(patch);
}

export const DRONE_STOP_X = 1.3; // the drone flight's hard stop, as a multiple of its estimate
export const VIDEO_JUDGE_CAP_USD = 2; // stop videos judged: at most this (the runner's videos.capUsd wins)

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const round2 = (x) => Math.round(x * 100) / 100;
const int = (x) => Math.round(num(x) ?? 0).toLocaleString('en-US');

const POOL_NAMES = { tiles: 'Map Tiles', dynamic: 'Dynamic Street View', static: 'Static Street View' };

/**
 * The review's line for plan.inset (dense Street View beside the drone film): {key: 'inset', label, usd: 0,
 * value, note, free: true, warn?}, or null when the runner sent none. value: the panoramas; note: the pools they
 * come from, the days it takes, and the runner's note (what waits for next month's pools when the free pools
 * run short).
 */
export function insetLine(inset) {
  if (!inset || typeof inset !== 'object') return null;
  const panos = num(inset.panos);
  if (panos == null) return null;
  const pools = (Array.isArray(inset.pools) ? inset.pools : []).filter((x) => num(x?.panos) > 0)
    .map((x) => `${POOL_NAMES[x.pool] || String(x.pool)} ${int(x.panos)}`);
  const days = num(inset.days);
  const next = num(inset.nextMonth) ?? 0;
  const parts = [];
  if (pools.length) parts.push(`from ${pools.join(' + ')}`);
  if (days != null && days > 0) parts.push(days <= 1 ? 'today' : `about ${Math.round(days)} days`);
  const note = [parts.join(', '), String(inset.note || 'free pools only; the tour is published without it and gains it when it is done')]
    .filter(Boolean).join('; ');
  const km = num(inset.km);
  const usd = num(inset.usd) ?? 0;
  return { key: 'inset', label: 'Street inset', usd: 0, free: true, warn: next > 0 || usd > 0 || null,
    value: `${panos > 0 ? `about ${int(panos)} panoramas` : 'no panoramas'}${km != null ? ` over ${km} km` : ''}: free`, note };
}

/**
 * Route line, markers and active set for the New tour map: during candidate picking, the direct route with all
 * candidates and live ticks; on Review / Working / Done, the built route through the chosen stops (falling back to
 * the direct route on older requests) and only the chosen stops in visit order so numbers match the Review list.
 */
export function reviewMapData(req, showCandidates, ticks, orderedCands = []) {
  if (showCandidates) return { line: req?.route?.line || null, cands: orderedCands, ticks };
  const built = req?.review?.routeBuilt?.line?.length > 1 ? req.review.routeBuilt.line
    : req?.routeBuilt?.line?.length > 1 ? req.routeBuilt.line : null;
  const line = built || req?.route?.line || null;
  const byId = new Map((req?.candidates || []).map((c) => [String(c.id), c]));
  const chosen = chosenStops(req).map((s) => {
    const c = byId.get(s.id);
    return c && Number.isFinite(+c.lat) && Number.isFinite(+c.lon) ? { id: s.id, title: s.title || c.title, lat: +c.lat, lon: +c.lon } : null;
  }).filter(Boolean);
  if (chosen.length) return { line, cands: chosen, ticks: new Set(chosen.map((c) => c.id)) };
  return { line, cands: orderedCands, ticks };
}

/** The stops chosen, in route order: [{id, title, titleOriginal, kind, why, where}]. */
function chosenStops(req) {
  const ids = new Set((req?.selectedStopIds || []).map(String));
  const keep = (s) => !req?.selectedStopIds || ids.has(String(s.id));
  const shape = (s) => ({ id: String(s.id), title: s.title || String(s.id), titleOriginal: s.titleOriginal || '', kind: s.kind || '',
    why: s.why || s.what || s.blurb || '', where: s.where || '' });
  const byS = (a, b) => (num(a.s) ?? 0) - (num(b.s) ?? 0);
  if (Array.isArray(req?.review?.stops)) return req.review.stops.filter(keep).sort(byS).map(shape);
  return (req?.candidates || []).filter((c) => ids.has(String(c.id))).sort(byS).map(shape);
}

/**
 * The plan to show: {ready, stops, lines: [{key, label, value, usd?, note?, optIn?, on?, spent?, warn?}],
 * approveUsd, spentUsd, droneUsd, droneStopUsd, clipsUsd, clipsAvailable, withClips, hours}. clips: whether
 * the clips opt-in is ticked. ready false: no figures yet.
 */
export function planOf(req, { clips = false } = {}) {
  const rv = req?.review || null;
  const p = rv?.plan || null;
  const stops = chosenStops(req);
  // The drone flight (always: drone-first) and its hard stop.
  let droneUsd = num(p?.drone?.usd);
  if (droneUsd == null && !p && rv && droneOffered(rv)) droneUsd = num(cruiseOf(rv, {})?.usd) ?? num(rv.drone?.usd);
  const droneStopUsd = num(p?.drone?.stopUsd) ?? (droneUsd != null ? round2(droneUsd * DRONE_STOP_X) : null);
  // Generated clips: offered only when priced; they need the full Street View layout.
  const clipsUsd = num(p?.clips?.usd) ?? (!p && rv && clipsAllowed(rv, 'full') ? num(rv.clips?.usd) : null);
  const clipsAvailable = clipsUsd != null;
  const withClips = clips && clipsAvailable;
  const svKey = withClips ? 'full' : 'stops';
  // Street View: the stops' panoramas (drone-first), or every panorama when clips are on.
  const sv = (Array.isArray(p?.streetview) ? p.streetview.find((x) => x.key === svKey) : null) || (rv ? svOf(rv, svKey) : null);
  const loads = num(sv?.newLoads ?? sv?.loads);
  const freeLeft = num(rv?.allowance?.freeLeft);
  const svOverUsd = num(sv?.overUsd) ?? 0;
  const videosCap = num(p?.videos?.capUsd) ?? VIDEO_JUDGE_CAP_USD;
  const spentUsd = num(p?.grading?.spentUsd) ?? num(req?.rankerInfo?.usd) ?? 0;
  const ready = droneUsd != null && sv != null;
  const lines = [
    { key: 'drone', label: 'Drone flight', usd: droneUsd, value: droneUsd == null ? '…' : fmtUsd(droneUsd),
      note: droneStopUsd == null ? 'flown on AirGPU' : `flown on AirGPU; hard stop at ${fmtUsd(droneStopUsd)}` },
    svOverUsd > 0 || sv?.withinFree === false
      ? { key: 'streetview', label: 'Street View', usd: svOverUsd, value: `${int(loads)} loads: ${fmtUsd(svOverUsd)} past the free pool`,
        note: freeLeft == null ? '' : `${int(freeLeft)} free left this month`, warn: true }
      : { key: 'streetview', label: 'Street View', usd: 0, value: loads == null ? '…' : `${int(loads)} loads from the free pool`,
        note: freeLeft == null ? '' : `${int(freeLeft)} left this month` },
    // The dense inset beside the drone film (drone-led only: plan.inset.onlyWith), free, captured after Go.
    ...(() => {
      const ins = p?.inset;
      const only = Array.isArray(ins?.onlyWith) ? ins.onlyWith : ['stops'];
      const l = only.includes(svKey) ? insetLine(ins) : null;
      return l ? [l] : [];
    })(),
    { key: 'videos', label: 'Stop videos judged', usd: videosCap, value: `up to ${fmtUsd(videosCap)}` },
    { key: 'grading', label: 'Stop grading', usd: spentUsd, value: fmtUsd(spentUsd), note: 'already spent', spent: true },
  ];
  if (clipsAvailable) {
    lines.push({ key: 'clips', label: 'Generated clips', usd: clipsUsd, value: fmtUsd(clipsUsd), optIn: true, on: withClips,
      note: p?.clips?.note || 'Generated video between the Street View panoramas; needs Street View all along the route, so the total jumps' });
  }
  // The total: the runner's for this layout, else the lines' sum (grading is already spent: not in it).
  const sum = round2((droneUsd ?? 0) + videosCap + svOverUsd + (withClips ? clipsUsd : 0));
  const approveUsd = num(p?.totalUsd?.[withClips ? 'fullWithClips' : 'stops']) ?? sum;
  // The hours: today's review's minutes (the stops' panoramas or all of them, the drone, the clips).
  let hours = null;
  if (rv?.timeMin) {
    const t = rv.timeMin;
    const min = (num(withClips ? t.full : t.stops ?? t.sparse ?? t.full) ?? 0) + (num(t.droneExtra) ?? 0) + (withClips ? num(t.clipsExtra ?? t.clips) ?? 0 : 0);
    hours = min > 0 ? Math.round((min / 60) * 10) / 10 : null;
  }
  return { ready, stops, lines, approveUsd, spentUsd, droneUsd, droneStopUsd, clipsUsd, clipsAvailable, withClips, hours };
}

/** "about 3.5 h" / "about 40 min" / '' for the expected time. */
export function hoursText(h) {
  const x = num(h);
  if (x == null) return '';
  return x < 1 ? `about ${Math.max(5, Math.round((x * 60) / 5) * 5)} min` : `about ${Math.round(x * 10) / 10} h`;
}

const checkUsd = (a) => {
  for (const k of ['droneUsd', 'droneStopUsd', 'totalUsd']) if (!(a[k] > 0 && a[k] <= USD_MAX)) throw new Error(`${k} out of range`);
  if (!(a.clipsUsd >= 0 && a.clipsUsd <= USD_MAX)) throw new Error('clipsUsd out of range');
  return a;
};

/**
 * The one Go: everything approved up front. Drone-first (Street View at the stops); with clips ticked, full
 * Street View and the clips' price. removedStopIds: the stops removed on the review. Throws when the plan is
 * not ready or an amount is out of range.
 */
export function goPatch(plan, { removedStopIds = [], now = Date.now(), accelerate = null } = {}) {
  if (!plan?.ready) throw new Error('The plan is not ready yet');
  // A rented computer chosen for the film (src/gen/accelerate.js): options.accelerate and approvals.accelerateUsd; the PC
  // default (null) writes neither.
  const acc = acceleratePatch(accelerate);
  return {
    status: 'go_requested',
    options: { ...(plan.withClips ? { streetview: 'full', clips: true, drone: true } : { streetview: 'stops', clips: false, drone: true }), ...acc.options },
    ...acc.extra,
    approval: checkUsd({ v: 1, droneUsd: plan.droneUsd, droneStopUsd: plan.droneStopUsd, clipsUsd: plan.withClips ? plan.clipsUsd : 0,
      totalUsd: plan.approveUsd, removedStopIds: [...new Set(removedStopIds.map(String))].slice(0, 40), at: SERVER_TIME }),
    updatedAt: new Date(now).toISOString(),
  };
}

/** Remove a stop from the plan: the rest, back to the runner to re-route and re-estimate (free). */
export function removeStopPatch(req, stopId, now = Date.now()) {
  const keep = (req?.selectedStopIds || []).map(String).filter((id) => id !== String(stopId));
  return { selectedStopIds: keep, status: 'review_requested', updatedAt: new Date(now).toISOString() };
}

/** Whether a request was approved in one Go: nothing should ask again but a hold. */
export const approvedUpFront = (req) => req?.approval?.v === 1;

/** Back at the review because the stops changed and the new total is over the one approved: {approvedUsd, newUsd}. */
export function exceededOf(req) {
  const x = req?.approvalExceeded;
  if (req?.status !== 'review_ready' || !x) return null;
  return { approvedUsd: num(x.approvedUsd), newUsd: num(x.newUsd) };
}

/**
 * A hold the runner reports after Go (status held, held.reason): {message, usd, approval} with the release's
 * new approval: the held amount when the runner names one (held.droneUsd: the new drone estimate, and/or
 * held.totalUsd), else the same amounts again (a flight held after a retry), with a new time.
 */
export function holdOf(req) {
  if (req?.status !== 'held') return null;
  const h = req.held || {};
  const a = req.approval || null;
  let approval = null;
  if (a?.v === 1) {
    const drone = num(h.droneUsd);
    const droneUsd = drone ?? a.droneUsd;
    const droneStopUsd = drone != null ? round2(drone * DRONE_STOP_X) : a.droneStopUsd;
    const totalUsd = num(h.totalUsd) ?? round2(a.totalUsd + (drone != null ? drone - a.droneUsd : 0));
    approval = { ...a, droneUsd, droneStopUsd, totalUsd: Math.max(totalUsd, a.totalUsd), at: SERVER_TIME };
  }
  return { message: String(h.reason || h.message || 'The PC is holding this tour.'), usd: approval?.totalUsd ?? null, approval };
}

/** The new Go that releases a hold (a new approval). */
export function releasePatch(hold, now = Date.now()) {
  if (!hold?.approval) throw new Error('Nothing to release');
  return { status: 'go_requested', approval: checkUsd({ ...hold.approval }), updatedAt: new Date(now).toISOString() };
}

/** A request's or library entry's notes (the runner's: e.g. "videos not judged: spend cap"), as one short line. */
export function notesLine(x) {
  const notes = Array.isArray(x?.notes) ? x.notes : Array.isArray(x?.skipNotes) ? x.skipNotes : [];
  return notes.map((n) => String(n?.text ?? n)).filter(Boolean).join(' · ');
}
