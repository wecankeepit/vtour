// The dash-cam connector at play time (journey-pano-package/2, Nov 4, 2026): hard cuts from pano to
// pano at a rate the viewer chooses (panos a second), easing to the package's minRate into and out of
// each stop, each pano facing its precomputed road heading, its pre-blurred texture mixed in by rate.
// Pure: the offline player drives it each frame and draws what view() returns. See
// qa/connector-playback-design.md and engine/connector.py (prepare_v2).

export const DEFAULTS = { defaultRate: 12, minRate: 5, easeM: 50, hfov: 112.3, dwellHfov: 80, blurFullRate: 12 };

const smooth = (x) => {
  const t = Math.max(0, Math.min(1, x));
  return t * t * (3 - 2 * t);
};
const angDiff = (a, b) => ((((b - a) % 360) + 540) % 360) - 180;

/** Rate (panos a second) of pano k when the viewer asks for `rate`: eased toward minRate near stops. */
export function rateAt(pano, rate, cfg = DEFAULTS) {
  const lo = Math.min(cfg.minRate, rate);
  const e = pano.ease ?? 1;
  return lo + (rate - lo) * e;
}

/** Blur texture weight at a pano rate r: none at minRate and below, full at blurFullRate and above. */
export function blurMix(r, cfg = DEFAULTS) {
  const span = Math.max(1e-6, cfg.blurFullRate - cfg.minRate);
  return Math.max(0, Math.min(1, (r - cfg.minRate) / span));
}

/** The look for pano k: its road heading, eased onto its stop's look as ease goes to 0; and the fov. */
export function viewAt(panos, k, stopLook, cfg = DEFAULTS) {
  const p = panos[k];
  const e = p.ease ?? 1;
  let yaw = p.heading ?? 0;
  const look = p.easeStop != null ? stopLook(p.easeStop, p) : null;
  if (look != null) yaw = (yaw + (1 - smooth(e)) * angDiff(yaw, look) + 360) % 360;
  const w = p.easeStop != null ? 1 - smooth(e) : 0;
  return { yaw, fov: cfg.hfov + w * (cfg.dwellHfov - cfg.hfov) };
}

/**
 * The play-time clock. state: {k, holdLeft, stalls}. advance() spends dt on the current pano's hold;
 * when it runs out the next pano starts with a hold of 1 / rateAt(next, rate). Changing `rate` only
 * re-times the panos still to come (the current hold keeps what is left of it). A pano whose texture
 * is not ready yet holds the current one (a stall) instead of cutting to a blank.
 */
export function createClock(panos, cfg = DEFAULTS) {
  return { panos, cfg, k: 0, holdLeft: 0, stalls: 0, rate: cfg.defaultRate };
}

/** Move to pano k (a seek): its hold starts afresh. */
export function seekPano(clock, k) {
  clock.k = Math.max(0, Math.min(clock.panos.length - 1, k));
  clock.holdLeft = 1 / rateAt(clock.panos[clock.k], clock.rate, clock.cfg);
}

/**
 * Spend dt seconds. stopAt(k) -> true when pano k is an unvisited stop (the clock halts on it and
 * reports {stopped: k}); ready(k) -> whether pano k can be drawn. Returns {cuts, stopped}.
 */
export function advanceClock(clock, dt, { rate, stopAt = () => false, ready = () => true } = {}) {
  if (rate != null) clock.rate = rate;
  const out = { cuts: 0, stopped: null };
  if (clock.rate <= 0) return out;
  clock.holdLeft -= dt;
  let guard = 0;
  while (clock.holdLeft <= 0 && clock.k < clock.panos.length - 1 && guard < 64) {
    guard += 1;
    const nk = clock.k + 1;
    if (!ready(nk)) {
      clock.stalls += 1;
      clock.holdLeft = 0;
      break;
    }
    clock.k = nk;
    clock.holdLeft += 1 / rateAt(clock.panos[nk], clock.rate, clock.cfg);
    out.cuts += 1;
    if (stopAt(nk)) {
      out.stopped = nk;
      clock.holdLeft = Math.max(clock.holdLeft, 0);
      break;
    }
  }
  return out;
}
