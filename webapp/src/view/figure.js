// The tourer in the drone view: a little walking person (Walk) or a little tram (Ride) standing on
// its ground point, facing the direction of travel. It is built in metres about that point (east,
// north, up) at FIGURE_SCALE (TRAM_SCALE) x life size and projected through the shown frame's own camera pose, so
// it stands, faces and foreshortens like the scene under it, with a soft ground shadow. The geometry
// is pure (figureGeometry); drawFigure draws it through a projector.

export const FIGURE_SCALE = 7; // the walker: about 30 px tall in the side-by-side panel (~780 px wide) from the chase film's 180 m
// The tram: 3x already spans about 45 x 20 px there (it is 5.2 m long); at 7x it would cover a city block.
export const TRAM_SCALE = 3;
const R = 6371008.8;
const rad = (d) => (d * Math.PI) / 180;

/** The route's position at s: {lat, lon, g} interpolated along route rows [s, lat, lon, g]. */
export function routeAt(route, s) {
  let lo = 0;
  let hi = route.length - 1;
  if (s <= route[0][0]) hi = 1;
  else if (s >= route[hi][0]) lo = hi - 1;
  while (hi - lo > 1) {
    const m = (lo + hi) >> 1;
    if (route[m][0] <= s) lo = m;
    else hi = m;
  }
  const a = route[lo];
  const b = route[hi];
  const f = b[0] > a[0] ? Math.max(0, Math.min(1, (s - a[0]) / (b[0] - a[0]))) : 0;
  return { lat: a[1] + (b[1] - a[1]) * f, lon: a[2] + (b[2] - a[2]) * f, g: a[3] + (b[3] - a[3]) * f };
}

/** The unit (east, north) of travel along the route at s, over a few metres either side; dir -1 reverses it. */
export function routeHeading(route, s, dir = 1, spanM = 4) {
  const a = routeAt(route, s - spanM);
  const b = routeAt(route, s + spanM);
  const e = rad(b.lon - a.lon) * R * Math.cos(rad((a.lat + b.lat) / 2));
  const n = rad(b.lat - a.lat) * R;
  const len = Math.hypot(e, n) || 1;
  const k = dir < 0 ? -1 : 1;
  return [(k * e) / len, (k * n) / len];
}

/** A point east, north, up metres from (lat, lon, h). */
export function offsetLatLon(lat, lon, h, e, n, u) {
  return { lat: lat + (n / R) * (180 / Math.PI), lon: lon + (e / (R * Math.cos(rad(lat)))) * (180 / Math.PI), h: h + u };
}

/** The camera's position east, north, up of the ground point (lat, lon, g). */
export function cameraOffset(pose, lat, lon, g) {
  return [rad(pose.lon - lon) * R * Math.cos(rad(lat)), rad(pose.lat - lat) * R, pose.alt - g];
}

/** The legs' swing now, -1..1, from the gait (tour/gait.js): the steady cycle, or a pressed stride's hump. */
export function legSwing(g) {
  if (!g) return 0;
  let w = g.amp * Math.sin(g.phase);
  if (g.press) {
    const f = Math.min(1, Math.max(0, g.press.f));
    w += (g.press.n % 2 === 0 ? 1 : -1) * Math.sin(Math.PI * f);
  }
  return Math.max(-1, Math.min(1, w));
}

/**
 * The figure in metres about its ground point (east, north, up), already at FIGURE_SCALE (the tram TRAM_SCALE):
 * {shadow: {rx, ry} (along and across travel), parts: [...]} where a part is
 *   {kind: 'limb', a, b, width, colour, side} (a capsule from a to b; side -1 left, 1 right, 0 middle),
 *   {kind: 'head', c, r, colour}, or
 *   {kind: 'face', pts, normal, colour} (a flat quad, drawn when it faces the camera; the tram is all faces).
 * mode 'walk' (a person, legs and arms swinging with swing -1..1) or 'ride' (a tram).
 */
export function figureGeometry(mode, fwd, swing = 0, scale = mode === 'ride' ? TRAM_SCALE : FIGURE_SCALE) {
  const [fe, fn] = fwd;
  const right = [fn, -fe]; // east, north of the figure's right hand
  const P = (along, across, up) => [
    (fe * along + right[0] * across) * scale,
    (fn * along + right[1] * across) * scale,
    up * scale,
  ];
  if (mode === 'ride') {
    const L = 2.6; // half length
    const W = 1.1; // half width
    const z0 = 0.35;
    const z1 = 2.7;
    const parts = [];
    const quad = (pts, normal, colour) => parts.push({ kind: 'face', pts, normal, colour });
    const nf = [fe, fn, 0];
    const nr = [right[0], right[1], 0];
    // Body: four sides and the roof.
    quad([P(L, -W, z0), P(L, W, z0), P(L, W, z1), P(L, -W, z1)], nf, 'front');
    quad([P(-L, W, z0), P(-L, -W, z0), P(-L, -W, z1), P(-L, W, z1)], [-fe, -fn, 0], 'body');
    quad([P(-L, W, z0), P(L, W, z0), P(L, W, z1), P(-L, W, z1)], nr, 'body');
    quad([P(L, -W, z0), P(-L, -W, z0), P(-L, -W, z1), P(L, -W, z1)], [-nr[0], -nr[1], 0], 'body');
    quad([P(-L, -W, z1), P(L, -W, z1), P(L, W, z1), P(-L, W, z1)], [0, 0, 1], 'roof');
    // Windows: a band down each side and a windscreen, a hair outside the body.
    const e = 0.02;
    quad([P(-L + 0.4, W + e, 1.35), P(L - 0.4, W + e, 1.35), P(L - 0.4, W + e, 2.25), P(-L + 0.4, W + e, 2.25)], nr, 'glass');
    quad([P(L - 0.4, -W - e, 1.35), P(-L + 0.4, -W - e, 1.35), P(-L + 0.4, -W - e, 2.25), P(L - 0.4, -W - e, 2.25)], [-nr[0], -nr[1], 0], 'glass');
    quad([P(L + e, -W + 0.25, 1.3), P(L + e, W - 0.25, 1.3), P(L + e, W - 0.25, 2.3), P(L + e, -W + 0.25, 2.3)], nf, 'glass');
    quad([P(-L - e, W - 0.25, 1.3), P(-L - e, -W + 0.25, 1.3), P(-L - e, -W + 0.25, 2.3), P(-L - e, W - 0.25, 2.3)], [-fe, -fn, 0], 'glass');
    // Headlamps at the front.
    for (const s of [-1, 1]) {
      const c = s * (W - 0.35);
      quad([P(L + e, c - 0.15, 0.6), P(L + e, c + 0.15, 0.6), P(L + e, c + 0.15, 0.85), P(L + e, c - 0.15, 0.85)], nf, 'lamp');
    }
    return { shadow: { rx: (L + 0.5) * scale, ry: (W + 0.5) * scale }, parts };
  }
  // A person: hips at 0.92 m, shoulders 1.4 m, head 1.64 m (a little large, to read from above).
  const legA = rad(26) * swing;
  const armA = rad(30) * -swing;
  const parts = [];
  for (const side of [-1, 1]) {
    const a = legA * side; // the right leg forward on positive swing
    const hip = P(0, side * 0.1, 0.92);
    const foot = P(0.92 * Math.sin(a), side * 0.12, 0.92 * (1 - Math.cos(a)));
    parts.push({ kind: 'limb', a: hip, b: foot, width: 0.17 * scale, colour: 'legs', side });
  }
  parts.push({ kind: 'limb', a: P(0, 0, 0.95), b: P(0, 0, 1.4), width: 0.4 * scale, colour: 'shirt', side: 0 });
  for (const side of [-1, 1]) {
    const a = armA * side;
    const sh = P(0, side * 0.22, 1.4);
    const hand = P(0.62 * Math.sin(a), side * 0.27, 1.4 - 0.62 * Math.cos(a));
    parts.push({ kind: 'limb', a: sh, b: hand, width: 0.12 * scale, colour: 'shirt', side });
  }
  parts.push({ kind: 'head', c: P(0, 0, 1.64), r: 0.15 * scale, colour: 'skin' });
  return { shadow: { rx: 0.55 * scale, ry: 0.42 * scale }, parts };
}

const COLOURS = {
  legs: '#26303d',
  shirt: '#eb6e19',
  skin: '#e6b68e',
  body: '#d9601a',
  front: '#eb6e19',
  roof: '#f3ead6',
  glass: '#1f2a36',
  lamp: '#fff6d8',
};
const OUTLINE = 'rgba(15,15,15,0.85)';

/**
 * Draw the figure at a ground point. project(e, n, u) gives the pixel [x, y] of a point east, north,
 * up metres from it (or null behind the camera); cam is the camera's east, north, up offset from the
 * ground point (cameraOffset), ppm the pixels per metre there.
 */
export function drawFigure(ctx, project, cam, ppm, mode, fwd, swing) {
  const geo = figureGeometry(mode, fwd, swing);
  const c = project(0, 0, 0);
  if (!c) return;
  // Soft shadow: an ellipse on the ground (along and across travel), mapped through the projection.
  const ax = project(fwd[0] * geo.shadow.rx, fwd[1] * geo.shadow.rx, 0);
  const ay = project(fwd[1] * geo.shadow.ry, -fwd[0] * geo.shadow.ry, 0);
  ctx.save();
  if (ax && ay) {
    ctx.save();
    ctx.transform(ax[0] - c[0], ax[1] - c[1], ay[0] - c[0], ay[1] - c[1], c[0], c[1]);
    const grad = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
    grad.addColorStop(0, 'rgba(0,0,0,0.5)');
    grad.addColorStop(0.6, 'rgba(0,0,0,0.3)');
    grad.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(0, 0, 1, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  const px = (m) => Math.max(1.2, m * ppm);
  const outline = Math.max(1, Math.min(2, ppm * 0.25));
  const dist = (p) => Math.hypot(cam[0] - p[0], cam[1] - p[1], cam[2] - p[2]);
  if (mode === 'ride') {
    // Faces turned to the camera; a convex body's front faces never overlap, so the order is body,
    // then the details on it.
    const shown = geo.parts.filter((p) => {
      const m = p.pts.reduce((s, q) => [s[0] + q[0] / 4, s[1] + q[1] / 4, s[2] + q[2] / 4], [0, 0, 0]);
      return (cam[0] - m[0]) * p.normal[0] + (cam[1] - m[1]) * p.normal[1] + (cam[2] - m[2]) * p.normal[2] > 0;
    });
    const order = { body: 0, front: 0, roof: 0, glass: 1, lamp: 2 };
    shown.sort((a, b) => order[a.colour] - order[b.colour]);
    for (const p of shown) {
      const q = p.pts.map((v) => project(...v));
      if (q.some((v) => !v)) continue;
      ctx.beginPath();
      q.forEach((v, j) => (j ? ctx.lineTo(v[0], v[1]) : ctx.moveTo(v[0], v[1])));
      ctx.closePath();
      ctx.fillStyle = COLOURS[p.colour];
      ctx.fill();
      if (order[p.colour] === 0) {
        ctx.lineWidth = outline;
        ctx.strokeStyle = OUTLINE;
        ctx.stroke();
      }
    }
  } else {
    // Far limbs first, then the body, the near limbs and the head; each outlined.
    const limbs = geo.parts.filter((p) => p.kind === 'limb');
    const torso = limbs.find((p) => p.side === 0);
    const sides = limbs.filter((p) => p.side !== 0);
    const farSide = dist(geo.parts[0].a) > dist(geo.parts[1].a) ? geo.parts[0].side : geo.parts[1].side;
    const seq = [...sides.filter((p) => p.side === farSide), torso, ...sides.filter((p) => p.side !== farSide)];
    for (const p of seq) limb(ctx, project, p, px(p.width), outline);
    const head = geo.parts.find((p) => p.kind === 'head');
    const hc = project(...head.c);
    if (hc) {
      const r = Math.max(1.5, head.r * ppm);
      ctx.beginPath();
      ctx.arc(hc[0], hc[1], r, 0, Math.PI * 2);
      ctx.fillStyle = COLOURS.skin;
      ctx.fill();
      ctx.lineWidth = outline;
      ctx.strokeStyle = OUTLINE;
      ctx.stroke();
    }
  }
  ctx.restore();
}

function limb(ctx, project, p, width, outline) {
  const a = project(...p.a);
  const b = project(...p.b);
  if (!a || !b) return;
  ctx.beginPath();
  ctx.moveTo(a[0], a[1]);
  ctx.lineTo(b[0], b[1]);
  ctx.lineWidth = width + 2 * outline;
  ctx.strokeStyle = OUTLINE;
  ctx.stroke();
  ctx.lineWidth = width;
  ctx.strokeStyle = COLOURS[p.colour];
  ctx.stroke();
}
