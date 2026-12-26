// The drone films a tour has, one a ride speed (tour/speeds.js): the base film (manifest.drone.segments,
// flown at drone.flightMps, played at mps / flightMps) and worker2's pre-rendered speed films
// (manifest.drone.films[key] = {factor, fps, frames, durationS, segments, timeMap, holds}: base frames
// dropped to the speed, every stop's dwell kept at 1x). Every film maps to the base film's clock through
// its timeMap ([[tBase, tFilm], ...], piecewise linear, increasing in both), so the base track
// (drone/track.json: pose and s per base frame) serves them all: the player's place gives a base time,
// the film shown plays its own time for it, and a frame's pose is read at the base time it shows. Pure.

const IDENTITY = { toFilm: (t) => t, toBase: (t) => t, identity: true };

function interp(xs, ys, x) {
  const n = xs.length;
  if (x <= xs[0]) return ys[0] + (x - xs[0]) * (n > 1 ? (ys[1] - ys[0]) / (xs[1] - xs[0] || 1) : 1);
  if (x >= xs[n - 1]) return ys[n - 1] + (x - xs[n - 1]) * (n > 1 ? (ys[n - 1] - ys[n - 2]) / (xs[n - 1] - xs[n - 2] || 1) : 1);
  let lo = 0;
  let hi = n - 1;
  while (hi - lo > 1) {
    const m = (lo + hi) >> 1;
    if (xs[m] <= x) lo = m;
    else hi = m;
  }
  const f = (x - xs[lo]) / (xs[hi] - xs[lo] || 1);
  return ys[lo] + (ys[hi] - ys[lo]) * f;
}

/**
 * A film's clock against the base film's: {toFilm(tBase), toBase(tFilm)} from its timeMap knots
 * (increasing in both columns; outside them, the end slopes go on). No knots (the base film): identity.
 */
export function timeMapOf(knots) {
  const k = Array.isArray(knots) ? knots.filter((r) => Array.isArray(r) && Number.isFinite(+r[0]) && Number.isFinite(+r[1])) : [];
  if (k.length < 2) return IDENTITY;
  const tb = k.map((r) => +r[0]);
  const tf = k.map((r) => +r[1]);
  return { toFilm: (t) => interp(tb, tf, t), toBase: (t) => interp(tf, tb, t), identity: false };
}

/**
 * The tour's films by key: 'base' (its segments, identity clock) and each speed film the manifest lists
 * ({key, segments, map, fps, factor}). Films without segments are left out.
 */
export function filmsOf(man) {
  const out = new Map();
  const d = man?.drone;
  if (!d) return out;
  if (d.segments) out.set('base', { key: 'base', segments: d.segments, map: IDENTITY, fps: d.fps || 30, factor: 1 });
  for (const [key, f] of Object.entries(d.films || {})) {
    if (!f?.segments?.files?.length) continue;
    out.set(key, { key, segments: f.segments, map: timeMapOf(f.timeMap), fps: f.fps || d.fps || 30, factor: +f.factor || 1 });
  }
  return out;
}

/** The film a ladder entry plays: its own when the tour has it, else the base film. */
export function filmKeyFor(films, entry) {
  const k = entry?.film && entry.film !== 'base' ? entry.film : 'base';
  return films.has(k) ? k : 'base';
}

export const FILM_LEAD_S = 0.4; // while a switch waits, the spare film waits this far (in ride time) ahead of the place

/**
 * The spare film's next move while a speed switch waits (main.js stepFilms): {action: 'swap'} when its
 * frame is at the place now, {action: 'seek', to} when it is too far behind (or ahead) to be met, else
 * {action: 'wait'}. cur: the spare's time; want: the place's time in that film; vel: film seconds a second
 * at the place (its sign the direction); dtS: the frame loop's last step; frame: one frame of the film
 * (1/fps); ready: the spare can show its frame. "At the place" is within a frame, or within the distance
 * the place moves in one step of the frame loop (|vel| x dtS) when that is more, so a slow or throttled
 * loop (a frame a second) still meets the waiting frame instead of passing it and seeking again forever.
 */
export function spareStep({ cur, want, vel, dtS, frame, ready = true }) {
  const dir = Math.sign(vel);
  const tol = Math.max(frame, Math.abs(vel) * Math.max(0, dtS));
  const ahead = (cur - want) * (dir || 1); // how far the spare's frame is ahead of the place
  if (ready && (dir === 0 ? Math.abs(cur - want) <= frame : ahead <= Math.max(frame, tol) / 2 && ahead >= -tol)) return { action: 'swap' };
  const lead = dir * Math.min(1.5, Math.abs(vel) * FILM_LEAD_S);
  const off = dir === 0 ? Math.abs(cur - want) > frame : ahead < -tol || ahead > Math.abs(lead) + 0.5;
  return off ? { action: 'seek', to: Math.max(0, want + lead) } : { action: 'wait' };
}
