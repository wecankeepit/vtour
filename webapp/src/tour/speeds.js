// Ride speeds (the owner, 2026-11-22): five named speeds grounded in experience, in place of the m/s
// steps. A tour offers the ones its manifest lists (manifest.speeds, worker2: [{key, label, kmh, mps,
// film, rate, default?}], slow to fast; a long route has no walking), each with the drone film it plays:
// "base" (the film flown, at rate mps / drone.flightMps) or a pre-rendered speed film (drone.films[key],
// rate 1). Without manifest.speeds: walking, slow and fast driving on the base film (the old steps went to
// 25 m/s). Backwards: walking and slow driving only. Pure.

export const SPEEDS = [
  { key: 'walk', label: 'Walking', kmh: 5 },
  { key: 'slowDrive', label: 'Slow driving', kmh: 30 },
  { key: 'fastDrive', label: 'Fast driving', kmh: 100 },
  { key: 'slowPlane', label: 'Slow airplane', kmh: 250 },
  { key: 'fastPlane', label: 'Fast airplane', kmh: 900 },
].map((x) => ({ ...x, mps: x.kmh / 3.6 }));
export const REVERSE_KEYS = ['walk', 'slowDrive'];
export const LEGACY_KEYS = ['walk', 'slowDrive', 'fastDrive'];

/**
 * The speeds a tour offers, slow to fast: {key, label, kmh, mps, film, rate, default}. From
 * manifest.speeds (its keys among SPEEDS; the names and km/h are ours, its film and rate kept), else
 * LEGACY_KEYS on the base film.
 */
export function offeredSpeeds(man) {
  const listed = Array.isArray(man?.speeds) ? man.speeds : null;
  const byKey = new Map((listed || []).filter((x) => x && typeof x.key === 'string').map((x) => [x.key, x]));
  const keys = listed ? SPEEDS.filter((x) => byKey.has(x.key)).map((x) => x.key) : LEGACY_KEYS;
  const out = SPEEDS.filter((x) => keys.includes(x.key)).map((x) => {
    const m = byKey.get(x.key) || {};
    const film = typeof m.film === 'string' && m.film ? m.film : 'base';
    return { ...x, film, rate: Number.isFinite(+m.rate) && m.rate !== null ? +m.rate : null, default: m.default === true };
  });
  return out.length ? out : SPEEDS.filter((x) => LEGACY_KEYS.includes(x.key)).map((x) => ({ ...x, film: 'base', rate: null, default: false }));
}

/**
 * The ladder +/− step through: the reverse speeds (fastest first, v < 0), standing (v 0), then the
 * forward speeds (slow to fast). Entries {key, label, kmh, mps, v, film}.
 */
export function speedLadder(offered) {
  const fwd = offered.map((x) => ({ ...x, v: x.mps }));
  const back = offered.filter((x) => REVERSE_KEYS.includes(x.key)).reverse().map((x) => ({ ...x, v: -x.mps }));
  return [...back, { key: 'stand', label: 'Standing', kmh: 0, mps: 0, v: 0, film: null }, ...fwd];
}

/** The ladder index a tour starts on: the manifest's default, else walking, else slow driving, else the slowest. */
export function defaultRideIdx(ladder) {
  const fwd = ladder.map((x, i) => ({ x, i })).filter(({ x }) => x.v > 0);
  const pick = fwd.find(({ x }) => x.default) || fwd.find(({ x }) => x.key === 'walk') || fwd.find(({ x }) => x.key === 'slowDrive') || fwd[0];
  return pick ? pick.i : ladder.findIndex((x) => x.v === 0);
}

/** The ladder index of speed key in direction dir (+1 forward, -1 back), or -1. */
export function ladderIdx(ladder, key, dir = 1) {
  return ladder.findIndex((x) => x.key === key && Math.sign(x.v) === Math.sign(dir));
}

/** "Fast driving 100 km/h", "Walking back 5 km/h", "Standing". */
export function speedText(e) {
  if (!e || e.v === 0) return 'Standing';
  return `${e.label}${e.v < 0 ? ' back' : ''} ${e.kmh} km/h`;
}
