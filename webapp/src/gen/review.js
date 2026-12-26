// The review between choosing stops and starting a tour (docs/VTOUR-GENERATE.md, 2026-11-18): the PC
// answers "Review tour" (status review_requested) with `review`, and the person chooses Street View
// (full or sparse), generated clips and the drone film, seeing what each costs and how long the PC
// will take, before anything runs. Pure: the defaults, which choices may start, the totals and the
// words beside each choice.
//
// review = {routeM, rough, allowance: {used, freeLeft, stopAt, resetsOn, pools?, freePanos?},
//           streetview: [{key: "full" | "sparse", spacingM, panos, newLoads, withinFree, overUsd,
//                         sources?: [{pool: "dynamic" | "tiles" | "static", panos, days?}], beyondPools?}],
//           clips: {count, usd, onlyWith: ["full"]},
//           drone: {flightMin, usd, ratePerHourUsd, note, cruiseMps?, fps?, mode?,
//                   cruiseChoices?: [{cruiseMps, accelMps2, flightMin, usd, default}]},
//           timeMin: {full, sparse, clipsExtra, droneExtra}}
//           (2026-11-18, drone-led) also {key: "stops", spacingM: null, panos, ..., requiresDrone: true,
//           mapillary: {available, note}}: panoramas only at the stops, the drone film carrying the ride
// options = {streetview: "full" | "sparse" | "stops", clips: bool, drone: bool, droneCruiseMps?: number}
//           ("stops": the drone on and clips off, always)
//           (what "Start tour" writes; droneCruiseMps only for a drone speed other than the default)

export const DRONE_SETUP_MIN = 20; // the drone's setup, added to its flying time (worker2's tourreview)
export const CRUISE_MIN = 3;
export const CRUISE_MAX = 25;

export const SV_KEYS = ['full', 'sparse', 'stops'];

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const int = (x) => Math.round(num(x) ?? 0).toLocaleString('en-US');
export const fmtUsd = (v) => `$${(Math.round((num(v) ?? 0) * 100) / 100).toFixed(2)}`;

/** The Street View choices the PC offered, in the order full, sparse, stops. */
export function svOptions(review) {
  const list = Array.isArray(review?.streetview) ? review.streetview : [];
  return SV_KEYS.map((k) => list.find((s) => s && s.key === k)).filter(Boolean);
}
export const svOf = (review, key) => svOptions(review).find((s) => s.key === key) || null;

/** Clips can be chosen only with the Street View choices the PC names (full, today). */
export function clipsAllowed(review, streetview) {
  const c = review?.clips;
  if (!c || !(num(c.count) > 0)) return false;
  const only = Array.isArray(c.onlyWith) ? c.onlyWith : ['full'];
  return only.includes(streetview);
}
export const droneOffered = (review) => !!review?.drone && num(review.drone.usd) != null;

/** The drone speeds offered (Ride: several; Walk: one): [{cruiseMps, accelMps2, flightMin, usd, default}]. */
export function cruiseChoices(review) {
  const list = Array.isArray(review?.drone?.cruiseChoices) ? review.drone.cruiseChoices : [];
  return list.filter((c) => c && num(c.cruiseMps) != null && num(c.cruiseMps) >= CRUISE_MIN && num(c.cruiseMps) <= CRUISE_MAX);
}
const defaultCruise = (review) => {
  const cs = cruiseChoices(review);
  return (cs.find((c) => c.default) || cs[0] || null)?.cruiseMps ?? null;
};
/** The speed in use: the one chosen, else the default. */
export function cruiseOf(review, o) {
  const cs = cruiseChoices(review);
  return cs.find((c) => o?.droneCruiseMps != null && +c.cruiseMps === +o.droneCruiseMps) || cs.find((c) => c.default) || cs[0] || null;
}

/** Whether a Street View choice needs the drone (drone-led: the film carries the ride between stops). */
export const needsDrone = (review, key) => key === 'stops' || !!svOf(review, key)?.requiresDrone;

/** The choices the screen starts on. A Ride (mode "ride"; the review's drone.mode when not given):
 * Stops only, drone-led, with the drone on and clips off, whenever it is offered (the owner, 2026-11-21: the
 * drone-led layout is the default for new tours). Otherwise (a Walk): Full when it is inside the free
 * allowance, else Sparse when it is, else Stops only when offered; clips off, and the drone off unless the
 * choice needs it. Full and Sparse stay choices either way. Nothing is ever started by default. */
export function reviewDefaults(review, mode = review?.drone?.mode) {
  const full = svOf(review, 'full');
  const sparse = svOf(review, 'sparse');
  const stops = svOf(review, 'stops');
  if (mode === 'ride' && stops && droneOffered(review)) return { streetview: 'stops', clips: false, drone: true };
  let streetview = null;
  if (full?.withinFree) streetview = 'full';
  else if (sparse?.withinFree) streetview = 'sparse';
  else if (stops) streetview = 'stops';
  else if (sparse) streetview = 'sparse';
  else if (full) streetview = 'full';
  return { streetview, clips: false, drone: !!streetview && needsDrone(review, streetview) && droneOffered(review) };
}

/** A choice made valid against the review: clips off unless allowed with that Street View, the drone
 * off unless offered, and a drone speed only with the drone on, offered, and not the default. */
export function normalizeOptions(review, o = {}, mode = undefined) {
  const streetview = svOf(review, o.streetview) ? o.streetview : reviewDefaults(review, mode).streetview;
  // Stops only (drone-led): the drone on, locked, and clips off.
  const locked = needsDrone(review, streetview);
  const out = { streetview, clips: !locked && !!o.clips && clipsAllowed(review, streetview), drone: droneOffered(review) && (locked || !!o.drone) };
  if (out.drone && o.droneCruiseMps != null) {
    const c = cruiseChoices(review).find((x) => +x.cruiseMps === +o.droneCruiseMps);
    if (c && +c.cruiseMps !== +defaultCruise(review)) out.droneCruiseMps = +c.cruiseMps;
  }
  return out;
}

/** Minutes as words: "40 minutes", "about 6 hours", "about 10 days". */
export function fmtDuration(min) {
  const m = Math.max(0, num(min) ?? 0);
  if (m < 1.5) return '1 minute';
  if (m < 90) return `${Math.round(m)} minutes`;
  if (m < 48 * 60) {
    const h = Math.round(m / 60);
    return `about ${h} hour${h === 1 ? '' : 's'}`;
  }
  const d = Math.round(m / 1440);
  return `about ${d} days`;
}

/** "Dec 1" from "2026-12-01" (the allowance's reset date, read as a calendar date). */
export function fmtDay(iso) {
  const t = Date.parse(String(iso || ''));
  if (!Number.isFinite(t)) return String(iso || 'next month');
  return new Date(t).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

/**
 * The totals for a choice: {valid, why, usd, minutes, costLine, timeLine}. Valid: the Street View choice
 * exists and is inside this month's free allowance (one that is not cannot start this month).
 */
export function reviewTotals(review, options) {
  const o = normalizeOptions(review, options);
  const sv = svOf(review, o.streetview);
  let why = '';
  if (!sv) why = 'Choose how much Street View to load.';
  else if (needsDrone(review, sv.key) && !droneOffered(review)) why = 'Stops only needs the drone film, and none is offered for this route.';
  else if (!sv.withinFree) why = `${{ full: 'Full', sparse: 'Sparse', stops: 'Stops only' }[sv.key]} Street View needs more than this month’s free allowance: it cannot start this month.`;
  // The drone at the chosen speed (its cost, and its flying time plus the setup), when speeds are offered.
  const cr = o.drone ? cruiseOf(review, o) : null;
  const droneUsd = cr ? num(cr.usd) ?? 0 : num(review?.drone?.usd) ?? 0;
  const t = review?.timeMin || {};
  const droneMin = cr ? (num(cr.flightMin) ?? 0) + DRONE_SETUP_MIN : num(t.droneExtra) ?? 0;
  const usd = (o.clips ? num(review?.clips?.usd) ?? 0 : 0) + (o.drone ? droneUsd : 0);
  const minutes = (sv ? num(t[sv.key]) ?? 0 : 0) + (o.clips ? num(t.clipsExtra) ?? 0 : 0) + (o.drone ? droneMin : 0);
  return {
    valid: !why,
    why,
    usd,
    minutes,
    costLine: usd > 0 ? `Costs you: ${fmtUsd(usd)}` : 'Costs you: $0',
    timeLine: `About ${fmtDuration(minutes).replace(/^about /, '')} on the PC`,
    options: o,
  };
}

/** A Street View choice's label: "Full (a panorama about every 10 m: 1,200 panoramas)"; Stops only:
 * "Stops only, drone-led (panoramas at the 7 stops: 35 panoramas; the drone film carries the ride
 * between them)". nStops: the stops chosen. */
export function svLabel(sv, nStops = null) {
  if (sv?.key === 'stops') {
    const at = nStops != null ? `at the ${nStops} stop${nStops === 1 ? '' : 's'}` : 'at the stops';
    return `Stops only, drone-led (panoramas ${at}: ${int(sv.panos)} panoramas; the drone film carries the ride between them)`;
  }
  const every = `about every ${Math.round(num(sv?.spacingM) ?? 0)} m`;
  return sv?.key === 'full'
    ? `Full (a panorama ${every}: ${int(sv.panos)} panoramas)`
    : `Sparse (one ${every}: ${int(sv?.panos)} panoramas)`;
}

/** Stops only: what it adds between the stops (the PC's Mapillary note, else the plain line). */
export function mapillaryNote(sv) {
  if (sv?.key !== 'stops') return '';
  const n = sv.mapillary?.note;
  return typeof n === 'string' && n.trim() ? n.trim() : 'Mapillary photos are added between stops where they exist.';
}

/**
 * Where a Street View choice's panoramas come from, in plain words (the runner's pools: Street View,
 * Street View tiles, lower-resolution images): "Free this month: 3,476 from Street View, 2,555 from
 * Street View tiles over about 7 days (the capture pauses overnight and continues by itself)". '' when
 * the review has no sources (an older runner).
 */
export function sourcesLine(sv) {
  const src = Array.isArray(sv?.sources) ? sv.sources.filter((s) => s && num(s.panos) > 0) : null;
  if (!src || !src.length) return '';
  let overnight = false;
  const parts = src.map((s) => {
    const n = int(s.panos);
    if (s.pool === 'tiles') {
      const days = num(s.days) ?? 0;
      if (days > 1) overnight = true;
      return `${n} from Street View tiles${days > 1 ? ` over about ${Math.round(days)} days` : ''}`;
    }
    if (s.pool === 'static') return `${n} as lower-resolution images`;
    return `${n} from Street View`;
  });
  return `Free this month: ${parts.join(', ')}${overnight ? ' (the capture pauses overnight and continues by itself)' : ''}`;
}

/** What a Street View choice means against the allowance: {text, warn, info, free}. With the runner's
 * pools: the sources line, and (beyondPools > 0) the amber line; an older review: today's line. */
export function svNote(sv, allowance) {
  const info = num(sv?.overUsd) > 0 ? `Google would charge about ${fmtUsd(sv.overUsd)} (information only: nothing is bought)` : '';
  const free = allowance?.pools ? sourcesLine(sv) : '';
  if (free) {
    const beyond = num(sv?.beyondPools) ?? 0;
    if (beyond > 0 || !sv?.withinFree) {
      return { text: `Needs ${int(Math.max(1, beyond))} more than the free allowances: this choice cannot start this month`, warn: true, info, free };
    }
    return { text: free, warn: false, info: '', free: '' };
  }
  const left = num(allowance?.freeLeft) ?? 0;
  if (sv?.withinFree) return { text: `Inside this month’s free allowance (${int(left)} left, resets ${fmtDay(allowance?.resetsOn)})`, warn: false, info: '', free: '' };
  const need = Math.max(1, Math.round((num(sv?.newLoads) ?? num(sv?.panos) ?? 0) - left));
  return { text: `Needs ${int(need)} more than the free allowance: this choice cannot start this month`, warn: true, info, free: '' };
}

/** What the clips choice means. */
export function clipsNote(review, streetview) {
  const c = review?.clips;
  if (!c || !(num(c.count) > 0)) return 'No clips to generate on this route.';
  const what = `${fmtUsd(c.usd)}, ${int(c.count)} clips; charged only after your separate Approve tap, as today`;
  return clipsAllowed(review, streetview) ? what : `Only with Full Street View (${what})`;
}

/** Flying time as words: "about 40 minutes", "about 5.1 h". */
export function fmtFlight(min) {
  const m = num(min) ?? 0;
  return m >= 90 ? `about ${(m / 60).toFixed(1)} h` : `about ${Math.max(1, Math.round(m))} minutes`;
}

/** A drone speed's label: "10 m/s (about 5.1 h of flying, about $5.43)". */
export const cruiseLabel = (c) => `${+c.cruiseMps} m/s (${fmtFlight(c.flightMin)} of flying, about ${fmtUsd(c.usd)})`;
export const CRUISE_GUIDANCE = '10 m/s matches the test flights’ clean range; faster flights are shorter and cheaper, with more scenery popping in late.';

/** What the drone choice means (at the chosen speed). */
export function droneNote(review, o) {
  const d = review?.drone;
  if (!droneOffered(review)) return 'No drone film for this route.';
  const cr = cruiseOf(review, o);
  const min = cr ? cr.flightMin : d.flightMin;
  const usd = cr ? cr.usd : d.usd;
  return `${fmtFlight(min).replace(/^a/, 'A')} of flying, about ${fmtUsd(usd)}, flown by the manager, asked for when the tour gets there`;
}

/**
 * The runner's drone note split for the screen: {summary, details}. The summary is its first comma
 * groups up to the one naming the flying time ("The chase path flies at 10 m/s (ride), 5.1 h of flying
 * for 180.0 km"); the rest goes behind "details". A note with no flying time: its first sentence.
 */
export function splitDroneNote(note) {
  const s = String(note || '').trim();
  if (!s) return { summary: '', details: '' };
  // Comma groups at the top level (not inside parentheses).
  const groups = [];
  let depth = 0;
  let cur = '';
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (ch === '(') depth += 1;
    if (ch === ')') depth = Math.max(0, depth - 1);
    if (depth === 0 && (ch === ',' || ch === ';') && s[i + 1] === ' ') {
      groups.push(cur);
      cur = '';
      i += 1;
      continue;
    }
    cur += ch;
  }
  groups.push(cur);
  const k = groups.findIndex((g) => /\bof flying\b|\bflying\b|\bh\b|\bmin\b/.test(g));
  let summary;
  let rest;
  if (k >= 0) {
    // The groups up to the flying time, without what follows it in that group ("in real time ...").
    const head = groups.slice(0, k + 1);
    head[k] = head[k].replace(/^(.*?\bof flying(?: for [\d.,]+ ?k?m)?).*$/, '$1');
    summary = head.join(', ');
    rest = s.slice(s.indexOf(groups[k]) + head[k].length).replace(/^[,;\s]+/, '');
  } else {
    const m = /^(.*?[.;])\s+(.*)$/.exec(s);
    summary = m ? m[1].replace(/[.;]$/, '') : s;
    rest = m ? m[2] : '';
  }
  const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : t);
  return { summary: cap(summary.trim()), details: cap(rest.trim()) };
}

/** What was chosen, for the Estimate box after Start: "Street View full (1,200 panoramas) · clips off · drone off". */
export function chosenLine(options, review) {
  if (!options || typeof options !== 'object') return '';
  const sv = svOf(review, options.streetview);
  const svText = options.streetview === 'stops' ? `Street View at the stops only, drone-led${sv ? ` (${int(sv.panos)} panoramas)` : ''}`
    : `Street View ${options.streetview === 'sparse' ? 'sparse' : 'full'}${sv ? ` (${int(sv.panos)} panoramas)` : ''}`;
  const speed = options.drone && options.droneCruiseMps != null ? ` at ${+options.droneCruiseMps} m/s` : '';
  return `${svText} · clips ${options.clips ? 'on' : 'off'} · drone ${options.drone ? 'on' : 'off'}${speed}`;
}
