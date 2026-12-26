// The drone-led player's lower-left inset between stops (the owner, 2026-11-21: it never repeats the
// minimap): the street-level panorama nearest the tourer's route position s, looking the way the tourer
// travels, faded out when none lies within INSET_MAX_M. Pure; main.js loads and draws.
//
// Its list: the tour's inset.json (manifest.inset.file; worker2's dense capture, about one panorama every
// 20 m: {spacingM, gaps, panos: [{id, s, sBack?, lat, lon, heading, centerHeading, date, provider, credit,
// contributor, license, offsetM, file, lo, headingTrusted?}]}, sorted by s), else the manifest's own panos.
// A panorama on a foot spur (out and back over [s0, s1]) also stands at sBack (s0 + s1 - s) on the way back.

export const INSET_MAX_M = 50; // no panorama this close: the inset fades out (never a stale one, never a map)
export const INSET_FAST_MPS = 15; // above this ride speed, switch panoramas at most every INSET_SWITCH_MS
export const INSET_SWITCH_MS = 333; // about 3 a second: the inset does not strobe

/**
 * The index of an inset list: entries (as given) and their places on the route, sorted by s (a spur
 * panorama twice: at s and at sBack). Entries without a finite s are left out.
 */
export function insetIndex(list) {
  const entries = (list || []).filter((p) => p && Number.isFinite(+p.s));
  const at = [];
  entries.forEach((p, j) => {
    at.push({ s: +p.s, j });
    if (p.sBack != null && Number.isFinite(+p.sBack) && Math.abs(+p.sBack - +p.s) > 1e-6) at.push({ s: +p.sBack, j });
  });
  at.sort((a, b) => a.s - b.s);
  return { entries, at };
}

/** The entry nearest route position s: {j, d} (d metres of route), or null for an empty index. */
export function nearestInset(index, s) {
  const a = index?.at;
  if (!a?.length) return null;
  let lo = 0;
  let hi = a.length - 1;
  while (lo < hi) {
    const m = (lo + hi) >> 1;
    if (a[m].s < s) lo = m + 1;
    else hi = m;
  }
  let best = a[lo];
  if (lo > 0 && Math.abs(a[lo - 1].s - s) <= Math.abs(best.s - s)) best = a[lo - 1];
  return { j: best.j, d: Math.abs(best.s - s) };
}

/**
 * Where a photo was taken on the route as the tourer stands at s: its s, or on a foot spur its sBack (the
 * way back over the spur) when that is nearer.
 */
export function photoS(p, s) {
  const a = +p.s;
  const b = p.sBack != null && Number.isFinite(+p.sBack) ? +p.sBack : null;
  return b != null && Math.abs(b - s) < Math.abs(a - s) ? b : a;
}

/**
 * A photo's coverage for looking around it, when it is not a full sphere (fields hfovDeg / vfovDeg on the
 * entry, about its image centre and the horizon): {yc, yh, ph} against the look's base yaw (insetYaw), else
 * null (a full 360 x 180 panorama pans freely).
 */
export function photoLimits(p, baseYaw) {
  const hf = +p.hfovDeg;
  const vf = +p.vfovDeg;
  if (!(hf > 0 && hf < 359.5) && !(vf > 0 && vf < 179.5)) return null;
  const yc = ((((+p.centerHeading || 0) - baseYaw) % 360) + 540) % 360 - 180;
  return { yc, yh: hf > 0 && hf < 359.5 ? hf / 2 : 180, ph: vf > 0 && vf < 179.5 ? vf / 2 : 90 };
}

/**
 * The compass yaw to show entry p at, travelling dir: its road-forward heading (turned round going
 * back); a panorama whose north is unknown (headingTrusted false), its own image centre.
 */
export function insetYaw(p, dir) {
  if (p.headingTrusted === false) return ((+p.centerHeading || 0) + 360) % 360;
  return (((+p.heading || 0) + (dir < 0 ? 180 : 0)) % 360 + 360) % 360;
}

/**
 * The entries worth loading now, most wanted first: the one at s, then those the tourer will reach over
 * the next ~1.5 s (where the switches will land at speed), then the next two along dir.
 */
export function insetWants(index, s, dir, speed) {
  const out = [];
  const add = (x) => { if (x && x.d <= INSET_MAX_M && !out.includes(x.j)) out.push(x.j); };
  const d = dir < 0 ? -1 : 1;
  add(nearestInset(index, s));
  const v = Math.abs(speed) || 0;
  if (v > 0.5) for (let k = 1; k <= 4; k += 1) add(nearestInset(index, s + d * v * k * (INSET_SWITCH_MS / 1000) * 1.15));
  // The next two places along dir (whatever the speed: the first switch after a start or a slow ride).
  const a = index?.at || [];
  const n = nearestInset(index, s);
  if (n) {
    let i = a.findIndex((x) => x.j === n.j && Math.abs(Math.abs(x.s - s) - n.d) < 1e-9);
    for (let c = 0; c < 2 && i >= 0; c += 1) {
      i += d;
      if (i < 0 || i >= a.length) break;
      add({ j: a[i].j, d: Math.abs(a[i].s - s) });
    }
  }
  return out;
}

/**
 * What the inset shows from frame to frame: pick(s, speed, now, ready) -> {j, d} or null (fade out).
 * The nearest entry within INSET_MAX_M; above INSET_FAST_MPS a new one at most every INSET_SWITCH_MS (the
 * one shown stays meanwhile, while it is still within reach). ready(j) says whether entry j can be drawn:
 * an entry not loaded yet keeps the one shown (if within reach), else nothing.
 */
export function createInsetPicker(index, { maxM = INSET_MAX_M, fastMps = INSET_FAST_MPS, switchMs = INSET_SWITCH_MS } = {}) {
  let cur = null; // the entry shown
  let lastSwitch = -Infinity;
  const stats = { switches: 0, held: 0, off: 0 };
  const distTo = (j, s) => {
    const p = index.entries[j];
    const d = Math.abs(+p.s - s);
    return p.sBack != null && Number.isFinite(+p.sBack) ? Math.min(d, Math.abs(+p.sBack - s)) : d;
  };
  return {
    stats,
    get current() { return cur; },
    pick(s, speed, now, ready = () => true) {
      const n = nearestInset(index, s);
      const curD = cur == null ? Infinity : distTo(cur, s);
      if (!n || n.d > maxM) {
        if (cur != null) stats.off += 1;
        cur = null;
        return null;
      }
      if (n.j === cur) return { j: cur, d: curD };
      const throttled = Math.abs(speed) > fastMps && now - lastSwitch < switchMs;
      if ((throttled || !ready(n.j)) && cur != null && curD <= maxM) {
        stats.held += 1;
        return { j: cur, d: curD };
      }
      if (!ready(n.j)) {
        cur = null;
        return null;
      }
      cur = n.j;
      lastSwitch = now;
      stats.switches += 1;
      return { j: cur, d: n.d };
    },
    reset() {
      cur = null;
      lastSwitch = -Infinity;
    },
  };
}
