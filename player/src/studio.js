// Earth Studio round trip, import side: replay a 3D camera export JSON in the
// Cesium player.
//
// Format, as measured on a real Earth Studio export (Point-to-Point template,
// Mount Vernon Place to the Inner Harbor, 271 frames, "Global" coordinates;
// fixture qa/fixtures/earth-studio-mtvernon-harbor.json):
// - top level: name, width, height, frameRate, numFrames, durationSeconds,
//   cameraFrames[], trackPoints[] (may be empty);
// - cameraFrames[].coordinate {latitude, longitude, altitude}: geodetic degrees,
//   altitude in metres above sea level;
// - cameraFrames[].position {x, y, z}: NOT WGS84 ECEF. It is a spherical Earth,
//   (6,371,010 m + altitude) times the unit vector of (latitude, longitude),
//   which sits about 21 km from the WGS84 point. The importer uses coordinate;
//   position is only a fallback, decoded on that sphere;
// - cameraFrames[].rotation {x, y, z} in degrees: the camera axes in that
//   Earth-fixed frame are M = Rx(x) * Ry(y) * Rz(z), with the view direction
//   along +Z and screen up along -Y (fitted to the footage: nadir, north up, at
//   frames 0, 135 and 270, to within 1e-4);
// - cameraFrames[].fovVertical in degrees.
// Exports with track points and no usable rotation (the engine's synthetic
// fixture) aim at the first track point instead.
import * as Cesium from 'cesium';

const STUDIO_SPHERE_R = 6371010;
const DEG = Math.PI / 180;

export function trackPointPosition(tp) {
  if (tp?.position && Number.isFinite(tp.position.x)) return new Cesium.Cartesian3(tp.position.x, tp.position.y, tp.position.z);
  const a = tp?.coordinate?.position?.attributes;
  if (Array.isArray(a) && a.length >= 3) {
    const r = (i) => a[i]?.value?.relative;
    return Cesium.Cartesian3.fromDegrees(360 * r(0) - 180, 179.9998 * r(1) - 89.9999, 65117481 * r(2) + 1);
  }
  return null;
}

/** Geodetic {lat, lon, alt} of a frame: coordinate first, else the spherical position. */
function frameGeodetic(f) {
  const c = f?.coordinate;
  if (c && Number.isFinite(c.latitude) && Number.isFinite(c.longitude)) return { lat: c.latitude, lon: c.longitude, alt: c.altitude || 0 };
  const p = f?.position;
  if (p && Number.isFinite(p.x)) {
    const r = Math.hypot(p.x, p.y, p.z);
    return { lat: Math.asin(p.z / r) / DEG, lon: Math.atan2(p.y, p.x) / DEG, alt: r - STUDIO_SPHERE_R };
  }
  return null;
}

function rx(a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [[1, 0, 0], [0, c, -s], [0, s, c]];
}
function ry(a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [[c, 0, s], [0, 1, 0], [-s, 0, c]];
}
function rz(a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [[c, -s, 0], [s, c, 0], [0, 0, 1]];
}
const mul = (A, B) => A.map((row) => [0, 1, 2].map((j) => row[0] * B[0][j] + row[1] * B[1][j] + row[2] * B[2][j]));
const apply = (M, v) => M.map((row) => row[0] * v[0] + row[1] * v[1] + row[2] * v[2]);

/**
 * View direction and up of a frame as east/north/up components at the frame's
 * own location. Earth Studio's frame is a sphere, so its local east/north/up
 * at (lat, lon) are the geodetic formulas at the same numbers; the components
 * carry over to Cesium's WGS84 east/north/up there.
 */
export function frameAxesEnu(rotation, latDeg, lonDeg) {
  const M = mul(mul(rx(rotation.x * DEG), ry(rotation.y * DEG)), rz(rotation.z * DEG));
  const fwd = apply(M, [0, 0, 1]);
  const up = apply(M, [0, -1, 0]);
  const la = latDeg * DEG;
  const lo = lonDeg * DEG;
  const e = [-Math.sin(lo), Math.cos(lo), 0];
  const n = [-Math.sin(la) * Math.cos(lo), -Math.sin(la) * Math.sin(lo), Math.cos(la)];
  const u = [Math.cos(la) * Math.cos(lo), Math.cos(la) * Math.sin(lo), Math.sin(la)];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  return { fwd: [dot(fwd, e), dot(fwd, n), dot(fwd, u)], up: [dot(up, e), dot(up, n), dot(up, u)] };
}

/**
 * @param {object} json  the export
 * @param {{geoidOffsetM?: number}} opts  geoid undulation where the move flies
 *   (Studio altitudes are above sea level; Cesium wants ellipsoid heights)
 */
export function parseStudio(json, { geoidOffsetM = -33.4 } = {}) {
  const raw = json?.cameraFrames || [];
  const geo = raw.map(frameGeodetic);
  if (!geo.length || geo.some((g) => !g)) throw new Error('Earth Studio JSON has no usable cameraFrames[].coordinate or position');
  const datum = json.altitudeDatum || 'msl';
  const targets = (json.trackPoints || []).map(trackPointPosition).filter(Boolean);
  const hasRotation = raw.every((f) => f.rotation && [f.rotation.x, f.rotation.y, f.rotation.z].every(Number.isFinite))
    && raw.some((f) => f.rotation.x || f.rotation.y || f.rotation.z);
  const aim = hasRotation ? 'rotation' : targets.length ? 'trackPoint' : 'path';
  const frames = geo.map((g, i) => ({
    ...g,
    h: g.alt + (datum === 'msl' ? geoidOffsetM : 0),
    pos: Cesium.Cartesian3.fromDegrees(g.lon, g.lat, g.alt + (datum === 'msl' ? geoidOffsetM : 0)),
    axes: aim === 'rotation' ? frameAxesEnu(raw[i].rotation, g.lat, g.lon) : null,
    fovVertical: Number.isFinite(raw[i].fovVertical) ? raw[i].fovVertical : null,
  }));
  return {
    frames,
    target: targets[0] || null,
    aim,
    trackPoints: (json.trackPoints || []).map((t) => t.name || ''),
    fps: Number(json.frameRate) || 30,
    numFrames: Number(json.numFrames) || frames.length - 1,
    size: json.width && json.height ? { width: json.width, height: json.height } : null,
    altitudeDatum: datum,
    source: json.source || `Earth Studio export ${json.name || ''}`.trim(),
  };
}

const scratch = { m: new Cesium.Matrix4(), v: new Cesium.Cartesian3() };

/** Pose the camera on frame `i` and set its field of view; returns the frame's cartographic. */
export function applyFrame(camera, studio, i) {
  const n = studio.frames.length;
  const k = Math.max(0, Math.min(n - 1, i));
  const f = studio.frames[k];
  let dir;
  let up;
  if (studio.aim === 'rotation') {
    Cesium.Transforms.eastNorthUpToFixedFrame(f.pos, Cesium.Ellipsoid.WGS84, scratch.m);
    dir = Cesium.Matrix4.multiplyByPointAsVector(scratch.m, Cesium.Cartesian3.fromArray(f.axes.fwd), new Cesium.Cartesian3());
    up = Cesium.Matrix4.multiplyByPointAsVector(scratch.m, Cesium.Cartesian3.fromArray(f.axes.up), new Cesium.Cartesian3());
    Cesium.Cartesian3.normalize(dir, dir);
    Cesium.Cartesian3.normalize(up, up);
  } else {
    const tgt = studio.target || studio.frames[Math.min(n - 1, k + 15)].pos;
    dir = Cesium.Cartesian3.normalize(Cesium.Cartesian3.subtract(tgt, f.pos, new Cesium.Cartesian3()), new Cesium.Cartesian3());
    const upGeo = Cesium.Ellipsoid.WGS84.geodeticSurfaceNormal(f.pos, new Cesium.Cartesian3());
    const right = Cesium.Cartesian3.normalize(Cesium.Cartesian3.cross(dir, upGeo, new Cesium.Cartesian3()), new Cesium.Cartesian3());
    up = Cesium.Cartesian3.cross(right, dir, new Cesium.Cartesian3());
  }
  camera.setView({ destination: f.pos, orientation: { direction: dir, up } });
  if (f.fovVertical && camera.frustum instanceof Cesium.PerspectiveFrustum) {
    // Cesium's fov spans the wider side of the view.
    const aspect = camera.frustum.aspectRatio || 16 / 9;
    const v = f.fovVertical * DEG;
    camera.frustum.fov = aspect >= 1 ? 2 * Math.atan(Math.tan(v / 2) * aspect) : v;
  }
  return Cesium.Cartographic.fromDegrees(f.lon, f.lat, f.h);
}
