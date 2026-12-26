// Words for a drone-led tour (manifest layout "drone-led"), pure: the street view's attribution line for
// the panorama shown (Google's, or a Mapillary photo's own: creator, date, licence), and the between-
// stops card's next stop, distance and time at the speed ridden.

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);
const km = (m) => (m >= 1000 ? `${(m / 1000).toFixed(m >= 10000 ? 0 : 1)} km` : `${Math.round(m / 10) * 10} m`);
const mins = (s) => {
  if (s < 90) return `${Math.max(1, Math.round(s))} s`;
  const m = Math.round(s / 60);
  return m >= 90 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`;
};

/** A capture date as a day: epoch milliseconds (Mapillary's) or an ISO string, else as given. */
export function fmtCaptureDay(d) {
  if (d == null || d === '') return '';
  const n = typeof d === 'number' ? d : /^\d{11,}$/.test(String(d)) ? +d : null;
  if (n != null && Number.isFinite(n)) return new Date(n).toISOString().slice(0, 10);
  return String(d).slice(0, 10);
}

/**
 * The attribution line for panorama p: Mapillary's ("Mapillary · <credit> · <day> · CC BY-SA 4.0") for
 * a Mapillary photo (worker2's manifest: provider "mapillary"; "panoramax" the same way, credit the creator's name, license, date
 * in epoch ms; creator / author / capturedAt / licence also read); a Street View contributor's photosphere at a
 * stop ("© <photographer> · Street View <date>": contributor true, credit the name); else Google's ("© Google ·
 * Street View <date>"), with " · in-between: generated" while a generated clip plays. p null (the between-stops
 * card): ''.
 */
export function creditLine(p, { clip = false } = {}) {
  if (!p) return '';
  const open = { mapillary: 'Mapillary', panoramax: 'Panoramax' }[p.provider];
  if (open) {
    const day = fmtCaptureDay(p.date ?? p.capturedAt);
    const lic = p.license || p.licence || 'CC BY-SA';
    return [open, p.credit || p.creator || p.author || null, day || null, lic].filter(Boolean).join(' · ');
  }
  const who = p.contributor && p.credit ? p.credit : 'Google';
  return `© ${who} · Street View ${p.date || ''}${clip ? ' · in-between: generated' : ''}`.trim();
}

/**
 * The between-stops card for route position s, riding dir at speed v (m/s now; rideV the speed set,
 * when standing): {title, distM, timeS, distText, timeText, line}. The next stop in the travel direction,
 * else the route's end; opts.held (a stop index): that stop while it holds (held: true).
 */
export function betweenInfo(track, s, dir, v, rideV, { held = null } = {}) {
  // Held at a stop (its dwell, or standing on it): that stop, "here".
  const h = held != null ? track.stops.find((x) => x.i === held) : null;
  if (h) return { title: h.title, distM: 0, timeS: null, distText: 'here', timeText: '', stop: h.i, held: true, line: `At: ${h.title}` };
  const d = dir < 0 ? -1 : 1;
  const st = track.stopAhead(s + d * 1e-6, d);
  const toS = st ? st.panoS : d > 0 ? track.sMax : track.sMin;
  const distM = Math.abs(toS - s);
  const speed = Math.abs(num(v) ?? 0) > 0.5 ? Math.abs(v) : Math.abs(num(rideV) ?? 0);
  const timeS = speed > 0.1 ? distM / speed : null;
  const title = st ? st.title : d > 0 ? 'The end of the route' : 'The start of the route';
  const distText = km(distM);
  const timeText = timeS == null ? '' : `about ${mins(timeS)} at ${+speed.toFixed(1)} m/s`;
  return { title, distM, timeS, distText, timeText, stop: st ? st.i : null,
    line: `${st ? 'Next stop' : 'Next'}: ${title} · ${distText}${timeText ? ` · ${timeText}` : ''}` };
}

/**
 * On a foot spur (out to a stop off the road and back): "on foot to <stop>" on the way out, "back to the
 * road" on the way back (travelling dir), or '' off a spur.
 */
export function spurLine(track, s, dir) {
  const x = track.spurAt?.(s);
  if (!x) return '';
  const st = x.stop;
  if (!st) return 'on foot';
  const out = dir < 0 ? s > st.s + 0.05 : s < st.s - 0.05;
  if (Math.abs(s - st.s) <= 0.05) return `on foot at ${st.title}`;
  return out ? `on foot to ${st.title}` : 'back to the road';
}

/**
 * The drone-led status line's stop part (top left; the between-stops card's words moved there, 2026-11-21):
 * held at a stop, "at <stop>"; else "next stop <stop> · 1.2 km · about 3 min" at the speed ridden (or
 * set, standing), or the route's end.
 */
export function nextStopLine(track, s, dir, v, rideV, { held = null, maxTitle = Infinity } = {}) {
  const b = betweenInfo(track, s, dir, v, rideV, { held });
  // A very long name is cut with an ellipsis (the stop label shows it whole).
  const t = b.title.length > maxTitle ? `${b.title.slice(0, Math.max(1, maxTitle - 1)).trimEnd()}…` : b.title;
  if (b.held) return `at ${t}`;
  const time = b.timeS == null ? '' : ` · about ${mins(b.timeS)}`;
  return `${b.stop != null ? `next stop ${t}` : t.replace(/^The /, 'the ')} · ${b.distText}${time}`;
}

/** The Ride HUD's next-stop part: "next stop The Pagoda in 1.2 km" (or the end). */
export function nextStopHud(track, s, dir) {
  const d = dir < 0 ? -1 : 1;
  const st = track.stopAhead(s + d * 1e-6, d);
  if (!st) return `end in ${km(Math.abs((d > 0 ? track.sMax : track.sMin) - s))}`;
  return `next stop ${st.title} in ${km(Math.abs(st.panoS - s))}`;
}
