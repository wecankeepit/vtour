// The per-tour "accelerate" choice on the Review (the owner, 2026-12-02): the drone film renders on this PC for free,
// or he can have rented computers help, for an estimated price and a cap. Pure: what the screen shows, and the two
// fields a Go writes when a rented computer is chosen.
//
// The runner's review.drone.accelerate (engine/cloudrender.py review_fields):
//   {available, why?, local: {finishMin, finishText}, rootRequests, quota?, pricing?,
//    options: [{key: "w1", workers, finishS, finishText, localS, localText, speedup, usd, capUsd, cloudSharePct, ...}]}
// finishText is the whole film's finish time WITH that many workers; localS is the PC alone. The screen's "sooner" is the
// difference. The choice is recorded on the request, never assumed (engine/tourgen.py starts it only when both exist):
//   options.accelerate = {workers, capUsd}  and  approvals.accelerateUsd = capUsd
// The PC default sends neither. No field, or no option worth offering: nothing new on the screen.

import { USD_MAX } from './request.js';

export const WORKERS_MAX = 4; // the engine's MAX_WORKERS (cloudrender.py); the rules' limit

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const money = (v) => `$${(Math.round(v * 100) / 100).toFixed(2)}`;

/** Seconds as the engine words them: "47 min", "3 h 05 min". */
export function timeText(seconds) {
  const m = Math.round(Math.max(0, seconds) / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min` : `${m} min`;
}

/**
 * The choice to show, or null (nothing new on the screen): {local: {text, line}, options: [{key, workers, capUsd, usd, line,
 * detail}]}. An option the screen cannot state safely (no whole worker count, no finish time, no price or cap in range) is
 * dropped; with none left, or with available false, there is nothing to choose.
 */
export function accelerateOf(review) {
  const a = review?.drone?.accelerate;
  if (!a || typeof a !== 'object' || a.available === false || !Array.isArray(a.options)) return null;
  const localS = num(a.local?.finishMin) != null ? num(a.local.finishMin) * 60 : null;
  const options = [];
  for (const o of a.options) {
    const workers = num(o?.workers);
    const usd = num(o?.usd);
    const capUsd = num(o?.capUsd);
    const finishS = num(o?.finishS);
    const text = typeof o?.finishText === 'string' && o.finishText.trim() ? o.finishText.trim() : finishS != null ? timeText(finishS) : '';
    if (!Number.isInteger(workers) || workers < 1 || workers > WORKERS_MAX) continue;
    if (usd == null || usd < 0 || capUsd == null || !(capUsd > 0) || capUsd > USD_MAX || !text) continue;
    // How much sooner: the PC's time alone less this option's finish time (the option's own localS when it states it).
    const pcS = num(o?.localS) ?? localS;
    const saved = pcS != null && finishS != null && pcS > finishS ? pcS - finishS : null;
    const sooner = saved != null ? `Finish about ${timeText(saved)} sooner` : `Finish in about ${text}`;
    options.push({
      key: String(o?.key || `w${workers}`), workers, usd, capUsd, finishText: text,
      line: `${sooner} — estimated ${money(usd)}, capped at ${money(capUsd)}`,
      detail: `${workers === 1 ? 'One rented computer helps' : `${workers} rented computers help`}; done in about ${text} in all. ` +
        `It never spends more than ${money(capUsd)}.`,
    });
  }
  if (!options.length) return null;
  const localText = typeof a.local?.finishText === 'string' && a.local.finishText.trim() ? a.local.finishText.trim() : localS != null ? timeText(localS) : '';
  return { local: { text: localText, line: localText ? `Render on this PC: about ${localText}` : 'Render on this PC' }, options };
}

/** The option chosen (by key) if the review still offers it, else null: the PC. */
export const chosenAccelerate = (acc, key) => (acc && key ? acc.options.find((o) => o.key === key) || null : null);

/** What a Go adds for a rented-computer choice: options.accelerate and approvals.accelerateUsd (the dotted path, as the older
 * per-stage approvals are written). The PC default (null) adds nothing. */
export function acceleratePatch(choice) {
  if (!choice) return { options: {}, extra: {} };
  const workers = num(choice.workers);
  const capUsd = num(choice.capUsd);
  if (!Number.isInteger(workers) || workers < 1 || workers > WORKERS_MAX) throw new Error('workers out of range');
  if (!(capUsd > 0 && capUsd <= USD_MAX)) throw new Error('capUsd out of range');
  const cap = Math.round(capUsd * 100) / 100;
  return { options: { accelerate: { workers, capUsd: cap } }, extra: { 'approvals.accelerateUsd': cap } };
}

/** The Go button's words: the plan's amount, and the most a rented computer can add. */
export function goLabel(approveText, choice) {
  return choice ? `Go: approve ${approveText} and up to ${money(choice.capUsd)} for a rented computer` : `Go: approve ${approveText} and build`;
}

/** After Go, one plain line on the working screen (the request's options.accelerate), or ''. */
export function chosenNote(req) {
  const c = req?.options?.accelerate;
  const cap = num(c?.capUsd);
  const workers = num(c?.workers);
  if (!c || cap == null || workers == null) return '';
  return `${workers === 1 ? 'A rented computer' : `${workers} rented computers`} will help with the film, for at most ${money(cap)}.`;
}
