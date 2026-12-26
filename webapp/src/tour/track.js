// The route as the player sees it: panoramas in order along the rail (s in metres), the steps between
// neighbours (gate 19 clips), and the stops. Pure, built from a vtour-package/1 manifest.
//
// A drone-led tour (manifest layout "drone-led") has panoramas only around its stops: a step between
// panos more than 60 m apart is `far` (no clip), and the drone film carries the ride across it. Its
// position there comes from the route's own line (opts.route: [{s, lat, lon}], the drone track's or the
// minimap's), not the straight line between the two panos.

import { offeredSpeeds } from './speeds.js';

export const angDiff = (a, b) => ((((b - a) % 360) + 540) % 360) - 180;
export const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
export const smooth = (x) => {
  const t = clamp(x, 0, 1);
  return t * t * (3 - 2 * t);
};

export const FAR_NEAR_M = 40; // across a far step, a pano this close shows instead of the between-stops card

/** The route's line at s: {lat, lon, heading} interpolated along [{s, lat, lon}] (sorted by s), or null. */
export function routePoint(route, s) {
  if (!route || route.length < 2) return null;
  let lo = 0;
  let hi = route.length - 1;
  if (s <= route[0].s) hi = 1;
  else if (s >= route[hi].s) lo = hi - 1;
  while (hi - lo > 1) {
    const m = (lo + hi) >> 1;
    if (route[m].s <= s) lo = m;
    else hi = m;
  }
  const a = route[lo];
  const b = route[hi];
  const f = b.s > a.s ? clamp((s - a.s) / (b.s - a.s), 0, 1) : 0;
  const k = Math.cos((a.lat * Math.PI) / 180);
  const heading = ((Math.atan2((b.lon - a.lon) * k, b.lat - a.lat) * 180) / Math.PI + 360) % 360;
  return { lat: a.lat + f * (b.lat - a.lat), lon: a.lon + f * (b.lon - a.lon), heading };
}

export function createTrack(man, { route = null } = {}) {
  const panos = [...man.panos].sort((a, b) => a.s - b.s);
  const steps = [...man.steps].sort((a, b) => a.i - b.i);
  const stops = [...(man.stops || [])].sort((a, b) => a.s - b.s);
  const ps = panos.map((p) => p.s);
  const stopAtPano = new Map(stops.filter((st) => st.pano != null).map((st) => [st.pano, st]));
  const droneLed = man.layout === 'drone-led';
  const s0 = ps[0];
  const s1 = ps[ps.length - 1];
  // Where each stop holds (panoS; the name is older than the rule): a drone-led tour holds at the stop's
  // own s, whatever panoramas exist (the published Kardamyli tour held each stop at its panorama, up to
  // 680 m on); any tour holds there too when its panorama is more than FAR_NEAR_M of route away (or it has
  // none); otherwise at its panorama, as before. viewK / viewS: the panorama the stop shows (its own, or
  // a viewPano that sees the place from elsewhere), shown in the street view during the hold even when it
  // is not where the tour stands.
  // A panorama whose north is not known (a contributor's photosphere: worker2's headingTrusted /
  // viewHeadingTrusted false) is never aimed by a bearing: it opens at its own image centre, level.
  const untrusted = new Set();
  for (const st of stops) {
    const k = st.pano != null && panos[st.pano] ? st.pano : st.viewPano != null && panos[st.viewPano] ? st.viewPano : null;
    st.viewK = k;
    st.viewS = k != null ? panos[k].s : null;
    // The look from it at the place: its own pano's heading / pitch, or the viewPano's (viewHeading ...).
    const pick = k != null && k === st.pano;
    st.viewHeadingOf = pick ? st.heading : st.viewHeading ?? st.heading;
    st.viewPitchOf = pick ? st.pitch : st.viewPitch ?? st.pitch;
    st.viewTrusted = pick ? st.headingTrusted !== false : st.viewHeadingTrusted !== false && !(st.viewPano == null && st.headingTrusted === false);
    if (k != null && !st.viewTrusted) untrusted.add(k);
    const own = Number.isFinite(st.s) ? clamp(st.s, s0, s1) : st.viewS;
    st.panoS = droneLed || st.viewS == null || Math.abs(st.viewS - own) > FAR_NEAR_M ? own : st.viewS;
  }
  const line = Array.isArray(route) && route.length > 1 ? [...route].sort((a, b) => a.s - b.s) : null;
  // Foot spurs (2026-11-19, engine/stopreach.py): where the road ends short of a place, the route goes
  // out to it on foot and back, [{s0, s1, stopId, mode: "foot"}] in metres along the route; the stop's s
  // is the standing point inside the span. Each is matched to its stop by that (the manifest's stops
  // carry no id), else by stopId.
  const spurs = (Array.isArray(man.spurs) ? man.spurs : [])
    .filter((x) => x && Number.isFinite(x.s0) && Number.isFinite(x.s1) && x.s1 > x.s0)
    .map((x) => ({ s0: x.s0, s1: x.s1, mode: x.mode || 'foot',
      stop: (x.stopId != null && stops.find((st) => st.id != null && String(st.id) === String(x.stopId)))
        || stops.find((st) => st.s >= x.s0 - 1e-6 && st.s <= x.s1 + 1e-6) || null }))
    .sort((a, b) => a.s0 - b.s0);
  return {
    panos,
    steps,
    stops,
    /** Drone-led (the drone panel leads; panoramas only around the stops). */
    droneLed,
    /** The ride speeds this tour offers (tour/speeds.js: manifest.speeds, else walking to fast driving). */
    speeds: offeredSpeeds(man),
    route: line,
    spurs,
    /** The foot spur under s, or null. */
    spurAt(s) {
      return spurs.find((x) => s >= x.s0 - 1e-6 && s <= x.s1 + 1e-6) || null;
    },
    /** The next foot spur's near end ahead of s going dir: {spur, d} (d metres to it), or null. */
    spurAhead(s, dir) {
      let best = null;
      for (const x of spurs) {
        const d = dir > 0 ? x.s0 - s : s - x.s1;
        if (d >= 0 && (!best || d < best.d)) best = { spur: x, d };
      }
      return best;
    },
    /** Whether step i is a far step (no clip; the drone film carries the ride across it). */
    isFar(i) {
      return !!steps[i]?.far;
    },
    /** A step clip's length in seconds, first frame (pano a) to last (pano b). */
    clipT: man.clip ? (man.clip.frames - 1) / man.clip.fps : 5,
    sMin: ps[0],
    sMax: ps[ps.length - 1],
    stopAtPano,
    /** Whether pano k's heading can be trusted (false: a contributor's photosphere with an unknown north). */
    headingTrusted(k) {
      return !untrusted.has(k);
    },
    /** The stop that holds at s (within 5 cm), or null. */
    stopAt(s) {
      return stops.find((st) => Math.abs(st.panoS - s) < 0.05) || null;
    },
    /** Last pano index with s <= the given s (clamped to the route). */
    panoBefore(s) {
      let lo = 0;
      let hi = ps.length - 1;
      if (s <= ps[0]) return 0;
      if (s >= ps[hi]) return hi;
      while (hi - lo > 1) {
        const m = (lo + hi) >> 1;
        if (ps[m] <= s) lo = m;
        else hi = m;
      }
      return lo;
    },
    /** The step under s and how far along it is: {i, f} with f in 0..1 (the last pano: last step, f 1). */
    locate(s) {
      const k = Math.min(this.panoBefore(s), steps.length - 1);
      const st = steps[k];
      const g = st.s1 - st.s0;
      return { i: k, f: g > 0 ? clamp((s - st.s0) / g, 0, 1) : 1 };
    },
    nearestPano(s) {
      const k = this.panoBefore(s);
      if (k < ps.length - 1 && ps[k + 1] - s < s - ps[k]) return k + 1;
      return k;
    },
    /** The pano after (dir +1) or before (dir -1) s in the travel direction, s itself excluded. */
    nextPano(s, dir) {
      const k = this.panoBefore(s);
      if (dir > 0) return ps[k] > s + 1e-6 ? k : Math.min(k + 1, ps.length - 1);
      return ps[k] < s - 1e-6 ? k : Math.max(k - 1, 0);
    },
    /** Forward (road) heading at s, interpolated between the two panos around it (a far step: the route's). */
    headingAt(s) {
      const { i, f } = this.locate(s);
      if (steps[i]?.far && line) return routePoint(line, s).heading;
      const a = panos[steps[i].a].heading;
      const b = panos[steps[i].b].heading;
      return (a + f * angDiff(a, b) + 360) % 360;
    },
    latLonAt(s) {
      const { i, f } = this.locate(s);
      if (steps[i]?.far && line) {
        const p = routePoint(line, s);
        return { lat: p.lat, lon: p.lon };
      }
      const a = panos[steps[i].a];
      const b = panos[steps[i].b];
      return { lat: a.lat + f * (b.lat - a.lat), lon: a.lon + f * (b.lon - a.lon) };
    },
    /** The next stop at or beyond s in the travel direction, or null. */
    stopAhead(s, dir) {
      if (dir > 0) return stops.find((st) => st.panoS >= s - 1e-6) || null;
      for (let j = stops.length - 1; j >= 0; j -= 1) if (stops[j].panoS <= s + 1e-6) return stops[j];
      return null;
    },
  };
}
