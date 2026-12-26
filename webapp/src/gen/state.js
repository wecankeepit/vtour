// What the New tour screen shows for a request document and the runner's heartbeat (pure). The PC
// owns every status but candidates_requested, review_requested, go_requested and resume_requested
// (docs/VTOUR-GENERATE.md).

export const ONLINE_S = 60; // runners/pc.at younger than this: "PC online"
export const PICKUP_S = 5; // the runner polls every 2 s (active) to 5 s (idle)
export const REVIEW_WAIT_S = 60; // no review by then: offer "Start without review" (an older runner)

const ageS = (iso, now) => {
  const t = Date.parse(iso || '');
  return Number.isFinite(t) ? (now - t) / 1000 : Infinity;
};

/** The PC pill: {online, label, ageS}. */
export function runnerStatus(runner, now = Date.now()) {
  const a = ageS(runner?.at, now);
  const online = a < ONLINE_S;
  let label = 'PC offline';
  if (online) label = runner?.busyWith ? 'PC online · busy' : 'PC online';
  else if (Number.isFinite(a)) label = `PC offline (last seen ${fmtAgo(a)})`;
  return { online, label, ageS: a };
}

export function fmtAgo(s) {
  if (s < 90) return `${Math.round(s)} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 2 * 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export const fmtKm = (m) => (m >= 1000 ? `${(m / 1000).toFixed(m >= 10000 ? 0 : 1)} km` : `${Math.round(m)} m`);
export function fmtMin(s) {
  const m = Math.round(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.max(1, m)} min`;
}
export const fmtUsd = (v) => `$${(Math.round(+v * 100) / 100).toFixed(2)}`;

/** Travel time for the route: the PC's durationS for its mode, else walking 1.35 m/s, riding 6 m/s. */
export function travelS(route, mode) {
  if (route?.durationS && mode === 'walk') return route.durationS;
  const len = route?.lengthM || 0;
  return len / (mode === 'ride' ? 6 : 1.35);
}

/** Candidates in route order. */
export const ordered = (cands) => [...(cands || [])].sort((a, b) => (a.s ?? 0) - (b.s ?? 0));

// --- the graded stop ranker (worker3's runner, request field ranker: "grades") ---------------------

const GRADE_ORDER = 'ABCDEF';
/**
 * A candidate's grades ("AB": the first round's letter, then the second's; one letter if judged once;
 * the runner writes "–" for a round with no letter, e.g. "–B") as a badge: {text, tone: 'good' (A/B) |
 * 'warn' (C) | 'dim' (D/E/F), title}, the worse letter deciding the tone; null when there are none or
 * they are not letters A..F (and dashes).
 */
export function gradeBadge(grades) {
  const g = String(grades ?? '').trim().toUpperCase().replace(/-/g, '–');
  if (!/^[A-F–]{1,2}$/.test(g)) return null;
  const letters = [...g].filter((c) => c !== '–');
  if (!letters.length) return null;
  const worst = letters.reduce((w, c) => (GRADE_ORDER.indexOf(c) > GRADE_ORDER.indexOf(w) ? c : w));
  const title = g.length > 1 ? `Graded ${g[0] === '–' ? 'no letter' : g[0]}, then ${g[1] === '–' ? 'no letter' : g[1]}` : `Graded ${g}`;
  return { text: g, tone: 'AB'.includes(worst) ? 'good' : worst === 'C' ? 'warn' : 'dim', title };
}

/** The source's own text, offered behind "source text" only when it says something the paragraph does not. */
export function sourceTextShown(c) {
  const src = String(c?.sourceBlurb ?? '').trim();
  if (!src) return null;
  const norm = (s) => s.replace(/\s+/g, ' ').trim().toLowerCase();
  return norm(src) === norm(String(c?.blurb ?? '')) ? null : src;
}

const FALLBACK = {
  cap: 'this request’s ranking cap was reached, or the PC allows no spending',
  'day-cap': 'the day’s ranking budget is spent',
  error: 'the graded ranking failed',
  'no-key': 'the PC has no key for the graded ranking',
};
const centsText = (usd) => (+usd > 0 && +usd < 0.005 ? 'under $0.01' : fmtUsd(+usd || 0));
/**
 * The line under the suggestions from rankerInfo {used, asked, usd, fallback, model}. usd is what this
 * request has spent on paid ranking in all, across its asks (what the request cap counts), so a cached
 * "Ask again" shows the earlier total: "Graded by <model>: $0.03 so far for this request". A fallback
 * (used is then "minilm", the list the standard one): "Standard ranking used: <why>" (and what the
 * request had spent, if anything). The standard ranker as asked: nothing. Nothing without rankerInfo
 * (older requests).
 */
export function rankerLine(info) {
  if (!info || typeof info !== 'object') return '';
  const spent = +info.usd > 0 ? ` (${centsText(info.usd)} spent so far on this request)` : '';
  if (info.fallback) return `Standard ranking used: ${FALLBACK[info.fallback] || 'the graded ranking was not available'}${spent}`;
  if (info.used === 'grades') return `Graded by ${String(info.model || 'the model')}: ${centsText(info.usd)} so far for this request`;
  return '';
}

/** A why line that is the template, not the model's own words (whyFromModel false under grades). */
export const templateWhy = (c) => c?.grades != null && c?.whyFromModel === false;

/** The runner's own progress line (worker3's `progress.note`), if it wrote one. */
export function progressNote(req) {
  const n = req?.progress?.note;
  return typeof n === 'string' && n.trim() ? n.trim().slice(0, 300) : '';
}

/** The ticks the screen starts with: the stops sent for review (while reviewing), else the PC's
 * proposal (selected), else the first stopCount. */
export function initialTicks(req) {
  const c = ordered(req?.candidates);
  if (['review_requested', 'review_ready'].includes(req?.status) && Array.isArray(req.selectedStopIds)) {
    const known = req.selectedStopIds.filter((id) => c.some((x) => x.id === id));
    if (known.length) return new Set(known);
  }
  const sel = c.filter((x) => x.selected).map((x) => x.id);
  return new Set(sel.length ? sel : c.slice(0, req?.stopCount ?? 0).map((x) => x.id));
}

/** "1.6 km · 20 min walking · 4 of 9 stops ticked". */
export function summaryLine(req, ticks) {
  const r = req?.route;
  if (!r) return '';
  const n = (req.candidates || []).length;
  const k = ticks ? [...ticks].filter((id) => (req.candidates || []).some((c) => c.id === id)).length : 0;
  return `${fmtKm(r.lengthM || 0)} · ${fmtMin(travelS(r, req.mode))} ${req.mode === 'ride' ? 'riding' : 'walking'} · ${k} of ${n} stops ticked`;
}

/** The amount a stage's detail says it needs ("needs approval of $7.40", "needs your approval of $4.20"). */
export function detailUsd(detail) {
  const m = /needs (?:your )?approval of \$(\d+(?:\.\d+)?)/i.exec(String(detail || ''));
  return m ? +m[1] : null;
}

/**
 * The paid stages waiting on a person: [{stage, usd, label, ready, source, estimateUsd, mismatch}].
 * usd is what the PC says the stage needs (the stage's needUsd, else the figure in its detail), else
 * the estimate; an approval covers exactly that. ready: the PC is asking now (the stage blocked, or the
 * request awaiting approval): only then is Approve offered. (2026-11-17: an Approve pressed while the
 * document still held tourd's rough first estimate wrote $8.60 when the stage asked for $7.40.)
 */
export function pendingApprovals(req) {
  const e = req?.estimate || {};
  const skipped = new Set(req?.skipStages || []);
  const st = new Map((req?.stages || []).map((s) => [s.key, s]));
  const out = [];
  for (const [stage, label] of [['clips', 'Generated clips'], ['drone', 'Drone flight (flown by the manager)']]) {
    if (skipped.has(stage)) continue;
    const s = st.get(stage);
    if (s && ['done', 'skipped'].includes(s.state)) continue;
    const estimateUsd = Number.isFinite(+e[`${stage}Usd`]) && e[`${stage}Usd`] != null ? +e[`${stage}Usd`] : null;
    const need = Number.isFinite(+s?.needUsd) && s?.needUsd != null ? +s.needUsd : detailUsd(s?.detail);
    const usd = need ?? estimateUsd;
    if (!(usd > 0)) continue;
    const have = req.approvals?.[`${stage}Usd`];
    if (have != null && have >= usd - 1e-9) continue;
    out.push({ stage, usd, label, ready: s?.state === 'blocked' || req.status === 'awaiting_approval',
      source: need != null ? 'pc' : 'estimate', estimateUsd, estimateRough: e.rough === true,
      mismatch: need != null && estimateUsd != null && Math.abs(need - estimateUsd) > 0.005 });
  }
  return out;
}

/**
 * The line beside a button whose amount differs from the estimate. A rough estimate (tourd's first
 * guess, estimate.rough) is named as such; otherwise the difference is the contract's: the clips'
 * estimate counts what is still to go, while the approval (needUsd) is the request's total.
 */
export function mismatchLine(a) {
  if (a.estimateRough) {
    return `The PC now asks for ${fmtUsd(a.usd)} and Approve covers exactly that; the ${fmtUsd(a.estimateUsd)} in the estimate above is the rough early estimate.`;
  }
  return `Approve covers the total the PC asks for, ${fmtUsd(a.usd)} (what is already done included); the estimate above shows ${fmtUsd(a.estimateUsd)} still to go.`;
}

/**
 * At the press: the amount to write for `stage`, or why not. The amount is worked out again from the
 * newest snapshot and must equal the one on the button (the one the person saw).
 */
export function approvalAtPress(req, stage, shownUsd) {
  const now = pendingApprovals(req).find((a) => a.stage === stage);
  if (!now || !now.ready) return { ok: false, reason: 'not asked for now' };
  if (Math.abs(now.usd - shownUsd) > 0.005) return { ok: false, reason: 'changed', usd: now.usd };
  return { ok: true, usd: shownUsd };
}

/**
 * Which part of the screen to show and what its buttons may do:
 *   form        no request yet (or a new one being typed)
 *   waiting     candidates_requested: "sent, waiting for the PC" until the runner touches it
 *   candidates  candidates_ready: the list, Ask again, Go
 *   working     go_requested / estimating / rendering / awaiting_approval: estimate and stages
 *   done        done: Open tour
 *   error / cancelled
 */
export function phase(req, runner, now = Date.now()) {
  const pc = runnerStatus(runner, now);
  if (!req) return { phase: 'form', pc, canSend: pc.online };
  const status = req.status || 'draft';
  const base = { pc, status, canSend: pc.online };
  if (status === 'draft') return { ...base, phase: 'form' };
  if (status === 'candidates_requested') {
    const touched = ageS(req.runner?.at, now) < ageS(req.updatedAt, now); // the PC has seen this ask
    const waitedS = ageS(req.updatedAt, now);
    let note = 'Sent, waiting for the PC…';
    if (touched) note = 'The PC is finding the route and stops…';
    else if (!pc.online) note = 'Sent. The PC is off: it will pick this up when it is on.';
    else if (waitedS > 4 * PICKUP_S) note = `Sent ${fmtAgo(waitedS)}; the PC has not picked it up yet.`;
    return { ...base, phase: 'waiting', note, progress: progressNote(req) };
  }
  if (status === 'candidates_ready') return { ...base, phase: 'candidates' };
  if (status === 'review_requested') {
    // The PC works out what the tour would cost and take; an older runner never answers: after
    // REVIEW_WAIT_S the screen offers to start without a review (today's Go).
    const waitedS = ageS(req.updatedAt, now);
    let note = 'The PC is working out cost and time…';
    if (!pc.online) note = 'Sent. The PC is off: it will work out cost and time when it is on.';
    return { ...base, phase: 'reviewing', note, progress: progressNote(req), noReview: !req.review && waitedS > REVIEW_WAIT_S };
  }
  if (status === 'review_ready') return { ...base, phase: req.review ? 'review' : 'reviewing', note: '', noReview: !req.review };
  if (['go_requested', 'estimating', 'rendering', 'awaiting_approval', 'waiting_for_drone', 'waiting_for_flight', 'held'].includes(status)) {
    // Approved in one Go (approval v1): nothing is asked stage by stage; only a hold (status held) asks again.
    const approvals = req.approval?.v === 1 ? [] : pendingApprovals(req);
    let note = '';
    if (status === 'go_requested') note = pc.online ? 'Sent, waiting for the PC…' : 'Sent. The PC is off: it will start when it is on.';
    else if (status === 'estimating') note = 'Estimating…';
    else if (status === 'awaiting_approval') note = approvals.some((x) => x.ready) ? 'Waiting for your approval' : 'Waiting for the PC…';
    // A drone-led tour whose flight is approved and queued for the manager: it cannot finish without it.
    else if (status === 'waiting_for_drone') {
      const d = (req.stages || []).find((s) => s.key === 'drone')?.detail;
      note = `Waiting for the drone flight: the tour cannot finish without it${d ? ` (${d})` : ''}`;
    }
    // The one Go (approval v1): the flight queued (it finishes by itself), or held for a new approval.
    else if (status === 'waiting_for_flight') note = 'The drone flight is queued; the tour finishes by itself.';
    else if (status === 'held') note = 'On hold: see below.';
    // Already in the library while the place labels or the street inset finish (they run after its entry).
    const after = status === 'held' ? null : afterLibrary(req);
    if (after) note = `${after[0].toUpperCase()}${after.slice(1)}${note ? ` · ${note}` : ''}`;
    if (req.cancel && !['done', 'cancelled'].includes(status)) note = 'Cancelling at the next stage…';
    return { ...base, phase: 'working', approvals, note, canCancel: !req.cancel, after };
  }
  if (status === 'done') {
    const after = afterLibrary(req);
    const name = req.result?.title || req.result?.slug || 'the tour';
    return { ...base, phase: 'done', result: req.result || null, after,
      note: after ? `${name} is ${after}` : `Done: ${name} is in the library.` };
  }
  if (status === 'cancelled') return { ...base, phase: 'cancelled', canResume: true };
  if (status === 'resume_requested') {
    const note = pc.online ? 'Resuming: the PC keeps what is already done…' : 'Resume sent. The PC is off: it will pick this up when it is on.';
    return { ...base, phase: 'working', approvals: [], note, canCancel: !req.cancel, resuming: true };
  }
  if (status === 'error') return { ...base, phase: 'error', error: req.error || { message: 'The PC reported an error.' } };
  return { ...base, phase: 'waiting', note: `Status: ${status}` };
}

/** The estimate as display lines: [{label, value, warn?}]. */
export function estimateLines(e) {
  if (!e) return [];
  const out = [];
  if (e.rough) out.push({ label: '', value: 'A rough early estimate: the PC refines it shortly.', warn: true });
  const fits = e.loadsLeftThisMonth == null || (e.streetViewLoads ?? 0) <= e.loadsLeftThisMonth;
  out.push({ label: 'Panoramas', value: `${e.panos ?? '?'}${e.streetViewLoads != null ? ` (${e.streetViewLoads} Street View loads; ${e.loadsLeftThisMonth ?? '?'} free left this month)` : ''}`, warn: !fits });
  if (!fits) out.push({ label: '', value: 'This is more than the free Street View loads left this month: the panoramas stage will wait.', warn: true });
  out.push({ label: 'Generated clips', value: e.clips ? `${e.clips} clips · ${fmtUsd(e.clipsUsd || 0)}` : 'none' });
  out.push({ label: 'Drone flight', value: e.droneUsd ? `${fmtUsd(e.droneUsd)} · flown by the manager` : 'none' });
  if (e.minutes != null) out.push({ label: 'Time', value: `about ${Math.round(e.minutes)} min` });
  for (const n of e.notes || []) out.push({ label: '', value: String(n) });
  return out;
}

// --- after the library entry: the place labels and the street inset (worker3's pipeline, main 1c241c4) ------
// tourd's stage "places" (Place labels) runs after tourgen's library entry, for a drone-led tour; the dense
// street inset is not a stage but a queue (engine/insetq.py) that reports through the request's notes:
// "street inset: N of about M panoramas, more daily" while it captures, "street inset held: <reason>" on a
// hold, and no note once it is complete. A tour can be in the library while both are still finishing.

export const INSET_NOTE = 'street inset: ';
export const INSET_HELD_NOTE = 'street inset held: ';
const noteText = (n) => String(n?.text ?? n ?? '');
export const isInsetNote = (n) => noteText(n).startsWith(INSET_NOTE) || noteText(n).startsWith(INSET_HELD_NOTE);
const droneLedReq = (req) => req?.options?.streetview === 'stops';

/**
 * The street inset's progress as a stage row: {key: 'inset', label, state, detail, progress?}, or null when the
 * request has none (not drone-led, or a runner without the places stage, which queues it).
 */
export function insetStage(req) {
  const stages = Array.isArray(req?.stages) ? req.stages : [];
  const places = stages.find((s) => s.key === 'places');
  if (!places || !droneLedReq(req)) return null;
  const row = { key: 'inset', label: 'Street inset' };
  const notes = (Array.isArray(req?.notes) ? req.notes : []).map(noteText);
  const held = notes.find((n) => n.startsWith(INSET_HELD_NOTE));
  if (held) return { ...row, state: 'blocked', detail: `held: ${held.slice(INSET_HELD_NOTE.length)}` };
  const going = notes.find((n) => n.startsWith(INSET_NOTE));
  if (going) {
    const m = /^(\d[\d,]*) of about (\d[\d,]*) panoramas/.exec(going.slice(INSET_NOTE.length));
    const [have, est] = m ? [+m[1].replace(/,/g, ''), +m[2].replace(/,/g, '')] : [null, null];
    return { ...row, state: 'running', detail: going.slice(INSET_NOTE.length), ...(est > 0 ? { progress: Math.min(1, have / est) } : {}) };
  }
  if (req.status === 'done') return { ...row, state: 'done', detail: 'in the tour' };
  return { ...row, state: 'pending', detail: 'captured from the free pools after the library entry' };
}

/**
 * The progress list after Go: the runner's stages with Place labels moved after Library (it runs after the
 * library entry) and the street inset's row after it.
 */
export function progressStages(req) {
  const stages = Array.isArray(req?.stages) ? req.stages : [];
  const places = stages.find((s) => s.key === 'places');
  const out = stages.filter((s) => s.key !== 'places');
  const tail = [places, insetStage(req)].filter(Boolean);
  const at = out.findIndex((s) => s.key === 'library');
  out.splice(at < 0 ? out.length : at + 1, 0, ...tail);
  return out;
}

/**
 * "in your library · adding place labels" (· "adding the street inset (120 of about 1,028 panoramas, more
 * daily)" / "street inset held: ..."): the tour is in the library and something still finishes; else null.
 */
export function afterLibrary(req) {
  const stages = Array.isArray(req?.stages) ? req.stages : [];
  if (stages.find((s) => s.key === 'library')?.state !== 'done') return null;
  const parts = [];
  const places = stages.find((s) => s.key === 'places');
  if (places && ['pending', 'running'].includes(places.state)) parts.push('adding place labels');
  const inset = insetStage(req);
  if (inset?.state === 'running') parts.push(`adding the street inset (${inset.detail})`);
  else if (inset?.state === 'blocked') parts.push(`street inset ${inset.detail}`);
  else if (inset?.state === 'pending' && places?.state === 'done') parts.push('adding the street inset');
  return parts.length ? `in your library · ${parts.join(' · ')}` : null;
}

export const STAGE_ICON = { pending: '○', running: '◐', done: '●', blocked: '⏸', skipped: '–', error: '✕' };
