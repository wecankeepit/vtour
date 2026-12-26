// Rail access by distance s: interpolated position, ground height and heading.
// Pure functions (no Cesium) so the controller and tests can use them directly.

const DEG = Math.PI / 180;
const EARTH_R = 6371008.8;

/** Validate a parsed Rail JSON and index it for lookups. */
export function indexRail(rail) {
  if (!rail || !Array.isArray(rail.samples) || rail.samples.length < 2) {
    throw new Error('Rail has no samples');
  }
  const n = rail.samples.length;
  const s = new Float64Array(n);
  rail.samples.forEach((p, i) => {
    if (![p.s, p.lat, p.lon, p.heading].every(Number.isFinite)) {
      throw new Error(`Rail sample ${i} is incomplete`);
    }
    if (!Number.isFinite(p.groundEllM) && !Number.isFinite(p.groundM)) {
      throw new Error(`Rail sample ${i} has no ground height`);
    }
    s[i] = p.s;
  });
  const geoid = rail.heightDatum?.geoidOffsetM ?? -33.4;
  const stops = (rail.stops || []).map((st, i) => ({ ...st, index: i })).sort((a, b) => a.s - b.s);
  return { rail, s, n, length: s[n - 1], geoid, stops };
}

function bracket(idx, sv) {
  const { s, n } = idx;
  if (sv <= 0) return [0, 0];
  if (sv >= s[n - 1]) return [n - 1, 0];
  let lo = 0;
  let hi = n - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (s[mid] <= sv) lo = mid;
    else hi = mid;
  }
  return [lo, (sv - s[lo]) / (s[lo + 1] - s[lo])];
}

export function lerpAngleDeg(a, b, t) {
  const d = ((((b - a) % 360) + 540) % 360) - 180;
  return (a + d * t + 360) % 360;
}

/** {lat, lon, groundEllM, heading} at distance s (clamped to the rail). */
export function sampleAt(idx, sv) {
  const [i, t] = bracket(idx, sv);
  const a = idx.rail.samples[i];
  const b = idx.rail.samples[Math.min(i + 1, idx.n - 1)];
  const ga = Number.isFinite(a.groundEllM) ? a.groundEllM : a.groundM + idx.geoid;
  const gb = Number.isFinite(b.groundEllM) ? b.groundEllM : b.groundM + idx.geoid;
  return {
    lat: a.lat + (b.lat - a.lat) * t,
    lon: a.lon + (b.lon - a.lon) * t,
    groundEllM: idx.flatGround ? 0 : ga + (gb - ga) * t,
    heading: lerpAngleDeg(a.heading, b.heading, t),
  };
}

/** Point `dist` metres from lat/lon along `bearingDeg` (flat local approximation). */
export function offsetLatLon(lat, lon, bearingDeg, dist) {
  const b = bearingDeg * DEG;
  const dLat = (dist * Math.cos(b)) / EARTH_R;
  const dLon = (dist * Math.sin(b)) / (EARTH_R * Math.cos(lat * DEG));
  return { lat: lat + dLat / DEG, lon: lon + dLon / DEG };
}

/** Signed smallest difference b - a in degrees, in (-180, 180]. */
export function angleDiffDeg(a, b) {
  return ((((b - a) % 360) + 540) % 360) - 180;
}

/** The next stop at or after s that has not been visited, or null. */
export function nextStop(idx, sv, visited) {
  return idx.stops.find((st) => st.s >= sv - 0.5 && !visited.has(st.index)) || null;
}
