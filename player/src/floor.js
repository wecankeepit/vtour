// Mesh floor: keep the chase camera above the rendered Google 3D Tiles surface.
//
// Borrowed from godseye's meshFloorSampler.js / groundSnap.js / probeMeshFloorM
// and cut down to a single moving camera:
// - scene.sampleHeight forces a synchronous pick render, so probes are rationed
//   (a few points every PROBE_INTERVAL_MS, never per frame);
// - a probe that returns undefined (tiles not streamed) is not latched;
// - hits far below the ellipsoid are pick garbage, not ground;
// - the floor rises fast and falls slowly, so a gap between two rooftops does
//   not drop the camera into the street for one probe.
import * as Cesium from 'cesium';

const PROBE_INTERVAL_MS = 120;
const RISE_RATE_MPS = 60;
const FALL_RATE_MPS = 6;
const HOLD_MS = 1500;

export function createMeshFloor(scene, { exclude = () => [] } = {}) {
  const carto = new Cesium.Cartographic();
  let lastProbe = 0;
  let target = Number.NaN; // highest surface seen near the camera path, recently
  let targetAt = 0;
  let floor = Number.NaN; // smoothed value handed to the rig
  let groundBias = 0; // rendered ground minus Rail groundEllM, near the rail point
  let biasSamples = 0;
  const stats = { probes: 0, hits: 0, misses: 0 };

  function probe(lat, lon) {
    stats.probes += 1;
    try {
      Cesium.Cartographic.fromDegrees(lon, lat, 0, carto);
      const h = scene.sampleHeight(carto, exclude());
      if (Number.isFinite(h) && h > -150) {
        stats.hits += 1;
        return h;
      }
    } catch {
      /* depth picking unsupported or tiles mid-teardown */
    }
    stats.misses += 1;
    return Number.NaN;
  }

  /**
   * Probe the surface under the camera, ahead of it, and on the sight line,
   * when the interval has elapsed. `points` are {lat, lon}; `railPoint` also
   * carries the Rail's groundEllM, used to learn the SRTM-to-mesh bias.
   */
  function update(nowMs, points, railPoint) {
    if (nowMs - lastProbe < PROBE_INTERVAL_MS) return false;
    lastProbe = nowMs;
    let top = Number.NaN;
    for (const p of points) {
      const h = probe(p.lat, p.lon);
      if (Number.isFinite(h)) top = Number.isFinite(top) ? Math.max(top, h) : h;
    }
    if (railPoint) {
      const h = probe(railPoint.lat, railPoint.lon);
      const d = h - railPoint.groundEllM;
      // Only street-level answers teach the bias; rooftops and trees do not.
      if (Number.isFinite(d) && Math.abs(d - groundBias) < 12) {
        biasSamples += 1;
        groundBias += (d - groundBias) * (biasSamples < 5 ? 0.5 : 0.1);
      }
    }
    if (Number.isFinite(top)) {
      if (!Number.isFinite(target) || top >= target || nowMs - targetAt > HOLD_MS) {
        target = top;
        targetAt = nowMs;
      }
    }
    return true;
  }

  /** Smoothed floor (ellipsoid metres) after dt seconds, or NaN before any hit. */
  function value(dt) {
    if (!Number.isFinite(target)) return floor;
    if (!Number.isFinite(floor)) floor = target;
    const d = target - floor;
    floor += d > 0 ? Math.min(d, RISE_RATE_MPS * dt) : Math.max(d, -FALL_RATE_MPS * dt);
    return floor;
  }

  /** Floor right now, raised instantly to the latest probe (used for clearance checks). */
  function hard() {
    return Number.isFinite(target) ? Math.max(target, floor) : floor;
  }

  return { update, value, hard, probe, stats, bias: () => groundBias };
}
