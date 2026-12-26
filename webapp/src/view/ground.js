// Ground height (ellipsoid metres, the drone track's datum) anywhere near the route, from the route's own
// ground samples (track.json route rows [s, lat, lon, g], every few metres): the inverse-distance weighting
// of the nearest few within reach, so the street view's beam (view/frustum.js) lies on the ground beside
// the road and not on a flat plane. Away from the road it is the road's height round about (the package
// carries no terrain off the route). Pure.

const R = 6371008.8;
const rad = (d) => (d * Math.PI) / 180;
export const CELL_M = 100;

/** An index of route rows [s, lat, lon, g]: {at(lat, lon) -> g, near(lat, lon) -> metres to the nearest row}. */
export function createGroundIndex(route) {
  const rows = (route || []).filter((r) => r && Number.isFinite(r[1]) && Number.isFinite(r[2]) && Number.isFinite(r[3]));
  if (!rows.length) return { at: () => 0, near: () => Infinity };
  const lat0 = rows[0][1];
  const kx = (R * Math.cos(rad(lat0)) * Math.PI) / 180; // metres a degree of longitude
  const ky = (R * Math.PI) / 180;
  const xy = (lat, lon) => [(lon - rows[0][2]) * kx, (lat - lat0) * ky];
  const cells = new Map();
  const pts = rows.map((r) => {
    const [x, y] = xy(r[1], r[2]);
    const key = `${Math.floor(x / CELL_M)},${Math.floor(y / CELL_M)}`;
    if (!cells.has(key)) cells.set(key, []);
    const p = { x, y, g: r[3] };
    cells.get(key).push(p);
    return p;
  });
  function nearest(lat, lon, want = 6) {
    const k = Math.min(want, pts.length);
    const [x, y] = xy(lat, lon);
    const cx = Math.floor(x / CELL_M);
    const cy = Math.floor(y / CELL_M);
    let found = [];
    // Rings of cells outwards until k points are found and the ring is beyond the k-th nearest.
    for (let ring = 0; ring <= 20; ring += 1) {
      for (let i = -ring; i <= ring; i += 1) {
        for (let j = -ring; j <= ring; j += 1) {
          if (Math.max(Math.abs(i), Math.abs(j)) !== ring) continue;
          for (const p of cells.get(`${cx + i},${cy + j}`) || []) found.push({ p, d: Math.hypot(p.x - x, p.y - y) });
        }
      }
      if (found.length >= k) {
        found.sort((a, b) => a.d - b.d);
        found = found.slice(0, k);
        if (found[k - 1].d <= ring * CELL_M) break;
      }
    }
    if (found.length < k) {
      // Nothing near (over 2 km from the route): the nearest of all.
      found = pts.map((p) => ({ p, d: Math.hypot(p.x - x, p.y - y) })).sort((a, b) => a.d - b.d).slice(0, k);
    }
    return found.sort((a, b) => a.d - b.d);
  }
  return {
    at(lat, lon) {
      const ns = nearest(lat, lon);
      if (ns[0].d < 0.5) return ns[0].p.g;
      let w = 0;
      let g = 0;
      for (const { p, d } of ns) {
        const k = 1 / (d * d);
        w += k;
        g += k * p.g;
      }
      return g / w;
    },
    near(lat, lon) {
      return nearest(lat, lon, 1)[0].d;
    },
  };
}

/**
 * worker2's package terrain grid (manifest.terrain, 2026-11-22): Re:Earth ground on a regular lat/lon grid
 * (about 25 m cells, about 1 km either side of the route), raw little-endian int16 rows from the south edge,
 * columns from the west, height = offsetM + value * scaleM on the WGS84 ellipsoid (the drone track's datum);
 * value nodata outside the corridor. {at(lat, lon) -> metres, or null where no cell around has data}:
 * bilinear over the four cells, leaving out those without data. null when the buffer does not match.
 */
export function createTerrainGrid(h, buf) {
  if (!h || !buf) return null;
  const w = h.w | 0;
  const ht = h.h | 0;
  if (!(w > 1 && ht > 1) || buf.byteLength < w * ht * 2 || (h.bytes != null && buf.byteLength !== h.bytes)) return null;
  const v = new DataView(buf instanceof ArrayBuffer ? buf : buf.buffer, buf.byteOffset || 0, w * ht * 2);
  const nod = h.nodata ?? -32768;
  const scale = +h.scaleM || 0.1;
  const off = +h.offsetM || 0;
  const cell = (c, r) => {
    if (c < 0 || r < 0 || c >= w || r >= ht) return null;
    const x = v.getInt16((r * w + c) * 2, true);
    return x === nod ? null : off + x * scale;
  };
  return {
    at(lat, lon) {
      const fc = (lon - h.lon0) / h.dLon;
      const fr = (lat - h.lat0) / h.dLat;
      const c0 = Math.floor(fc);
      const r0 = Math.floor(fr);
      const tx = fc - c0;
      const ty = fr - r0;
      let sw = 0;
      let sg = 0;
      for (const [c, r, k] of [[c0, r0, (1 - tx) * (1 - ty)], [c0 + 1, r0, tx * (1 - ty)], [c0, r0 + 1, (1 - tx) * ty], [c0 + 1, r0 + 1, tx * ty]]) {
        const g = cell(c, r);
        if (g == null || k <= 0) continue;
        sw += k;
        sg += k * g;
      }
      return sw > 1e-9 ? sg / sw : null;
    },
  };
}
