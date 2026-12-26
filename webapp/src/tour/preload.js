// What to load next, by travel time rather than by step count, and which pano to show when the
// current step's clip is not playable. Pure.
//
// preloadPlan: where the rider will be within AHEAD_S seconds at the current speed (at least through
// the next step). Clips: the steps
// in that window whose clip can still be ready while there is something of the step left to show
// (a load takes about loadS; a step reached sooner than that, or left before half of it would be
// shown, is skipped: it shows panos), at most `slots` of them, nearest first; the current step leads
// when it can still be shown. Panos: the pano nearest to s, then those ahead through the window (and
// one behind), nearest first; the small ones (lo) carry a ride, the full ones (hi) only the panos the
// rider stands at or reaches slowly, and the next stop's pano (stopK) once it is in the window.
//
// pickPano: the pano to draw: the one nearest to s when it is ready (full size first), else the ready
// pano nearest to s, so the street view always follows s as closely as what has loaded allows.

export const AHEAD_S = 2.5;
export const MIN_SPEED = 1.4; // a slower or standing rider still preloads the next step or two
export const HI_SPEED = 4; // m/s: faster than this, full-size panos only for where the rider stops

/** The step under s for travel direction dir (as view() picks it: at a pano going back, the step behind). */
export function stepAt(track, s, dir) {
  let { i, f } = track.locate(s);
  if (dir < 0 && f === 0 && i > 0) i -= 1;
  return i;
}

export function preloadPlan(track, { s, v = 0, dir = 1, loadS = 1, slots = 2, aheadS = AHEAD_S, panoLimit = 8, stopK = null, stopS = null }) {
  const steps = track.steps;
  const d = dir < 0 ? -1 : 1;
  const speed = Math.max(Math.abs(v), MIN_SPEED);
  const i0 = stepAt(track, s, d);
  // At least through the next step, however slow (a standing walker's next taps).
  const nxt = steps[Math.max(0, Math.min(steps.length - 1, i0 + d))];
  const far = s + d * speed * aheadS;
  const reach = d > 0 ? Math.max(far, nxt.s1) : Math.min(far, nxt.s0);
  const clips = [];
  for (let j = i0; j >= 0 && j < steps.length && clips.length < slots; j += d) {
    const st = steps[j];
    const enter = d > 0 ? st.s0 : st.s1; // where the rider comes into step j
    const leave = d > 0 ? st.s1 : st.s0;
    if ((d > 0 && enter > reach) || (d < 0 && enter < reach)) break;
    if (!st.clip) continue;
    const tIn = Math.max(0, (d * (enter - s)) / speed); // seconds until step j starts
    const tOut = Math.max(0, (d * (leave - s)) / speed); // seconds until it is left
    const half = j === i0 ? tOut / 2 : tIn + (tOut - tIn) / 2;
    if (half < loadS) continue; // it could only be ready for less than half of what is left of it
    clips.push({ i: j, dir: d, tIn: +tIn.toFixed(2) });
  }
  // Panos: nearest, then ahead through the window (+1 beyond), then the one behind.
  const near = track.nearestPano(s);
  const panos = [near];
  const add = (k) => { if (k >= 0 && k < track.panos.length && !panos.includes(k)) panos.push(k); };
  for (let k = near + d; k >= 0 && k < track.panos.length && panos.length < panoLimit; k += d) {
    add(k);
    const ps = track.panos[k].s;
    if ((d > 0 && ps > reach) || (d < 0 && ps < reach)) break;
  }
  add(near - d);
  // Full-size panos (a MB or more each) only where they will be looked at: standing or walking, the
  // pano under the rider and the next; riding fast, none but the next stop's, where the ride halts.
  const slow = Math.abs(v) <= HI_SPEED;
  const hi = slow ? panos.slice(0, 2) : [];
  // The next stop's panorama (stopK: the one it shows, its own or a viewPano seeing it from elsewhere),
  // once the stop is in the window: where it holds (stopS) between here and reach, or, without stopS,
  // the panorama itself in the window. Added to the list too: a viewPano may lie outside it.
  const stopIn = stopS != null ? (d > 0 ? stopS >= s - 1 && stopS <= reach : stopS <= s + 1 && stopS >= reach)
    : panos.includes(stopK) || stopK === near;
  if (stopK != null && stopIn) {
    add(stopK);
    if (!hi.includes(stopK)) hi.push(stopK);
  }
  return { clips, panos, hi, reach: +reach.toFixed(2), speed };
}

/**
 * The pano to draw for s: {k, size: 'hi'|'lo', exact} from ready(k, size) -> bool. The nearest pano
 * when it is ready (hi first), else the ready pano nearest to s (lo or hi), else null.
 */
export function pickPano(track, s, ready, wantK = track.nearestPano(s)) {
  if (ready(wantK, 'hi')) return { k: wantK, size: 'hi', exact: true };
  if (ready(wantK, 'lo')) return { k: wantK, size: 'lo', exact: true };
  let best = null;
  for (let r = 1; r < track.panos.length; r += 1) {
    for (const k of [wantK - r, wantK + r]) {
      if (k < 0 || k >= track.panos.length) continue;
      const size = ready(k, 'hi') ? 'hi' : ready(k, 'lo') ? 'lo' : null;
      if (!size) continue;
      const dist = Math.abs(track.panos[k].s - s);
      if (!best || dist < best.dist) best = { k, size, exact: false, dist };
    }
    // Panos further out by index are further in s too: stop once a found one is nearer than this ring.
    if (best) {
      const lo = Math.max(0, wantK - r - 1);
      const hiK = Math.min(track.panos.length - 1, wantK + r + 1);
      if (Math.min(Math.abs(track.panos[lo].s - s), Math.abs(track.panos[hiK].s - s)) >= best.dist) break;
    }
  }
  if (!best) return null;
  return { k: best.k, size: best.size, exact: false };
}
