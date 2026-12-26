// Project a ground point into the drone film's frame from that frame's camera pose (lat, lon,
// ellipsoid altitude, heading, pitch, roll; horizontal field of view). Local east-north-up about the
// camera: fine over the few kilometres of a route. Pure.

const R = 6371008.8;
const rad = (d) => (d * Math.PI) / 180;

/** Returns {x, y} in 0..1 of the frame (y down) and z (metres ahead), or null behind the camera. */
export function projectPoint(pose, lat, lon, h, hfovDeg, aspect) {
  const k = Math.cos(rad(pose.lat));
  const e = rad(lon - pose.lon) * R * k;
  const nn = rad(lat - pose.lat) * R;
  const u = h - pose.alt;
  const hd = rad(pose.heading);
  const p = rad(pose.pitch);
  // Camera basis in ENU: forward f, right r, up up.
  const f = [Math.sin(hd) * Math.cos(p), Math.cos(hd) * Math.cos(p), Math.sin(p)];
  const r0 = [Math.cos(hd), -Math.sin(hd), 0];
  const up0 = [r0[1] * f[2] - r0[2] * f[1], r0[2] * f[0] - r0[0] * f[2], r0[0] * f[1] - r0[1] * f[0]];
  const ro = rad(pose.roll || 0);
  const r = r0.map((x, j) => x * Math.cos(ro) + up0[j] * Math.sin(ro));
  const up = up0.map((x, j) => x * Math.cos(ro) - r0[j] * Math.sin(ro));
  const d = [e, nn, u];
  const z = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
  if (z <= 1) return null;
  const tx = Math.tan(rad(hfovDeg) / 2);
  const ty = tx / aspect;
  const x = (d[0] * r[0] + d[1] * r[1] + d[2] * r[2]) / z / tx;
  const y = (d[0] * up[0] + d[1] * up[1] + d[2] * up[2]) / z / ty;
  return { x: 0.5 + x / 2, y: 0.5 - y / 2, z };
}
