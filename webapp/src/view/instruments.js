// Orientation instruments: a compass lying on the ground at the shutter point in the drone view
// (the owner, 2026-11-23, in place of the cone and the top-centre dial), and a pitch scale for the street view.
//
// The ground compass: a circle on the ground about the place the street view is taken from, projected
// through the drone camera (so a foreshortened ellipse in the oblique view), a constant GROUND_R px across
// its major axis whatever the distance. No fill: a thin rim, N/E/S/W ticks, a small N, a tiny centre dot.
// An orange band on the rim covers what the street view shows (the triptych's three screens, with a tick
// where two meet; a single inset's hfov), following drags live; faded while no street view is shown. The
// centre screen's bearing ("227° SW") in small type beside it. Off frame or behind the camera: clamped to
// the frame's nearest edge, inset by its size.
//
// The pitch scale (shown while the street view is dragged, pinched or zoomed, fading PITCH_HOLD_MS after):
// a short vertical scale from -90° (straight down) through the horizon (0, marked) to +90° (straight up),
// a marker at the current pitch with its value, the range the panorama does not cover (a partial one's
// vfovDeg) greyed. Above the centre street screen (one scale: the three screens share the pitch); on a
// narrow screen beside the single inset.
//
// Pure but for the canvases they are given.

export const NARROW_PX = 900;
export const GROUND_R = 35; // the ground compass's half major axis, px (about 70 across)
export const GROUND_R_NARROW = 24; // under NARROW_PX (about 48 across)
export const GROUND_MIN_RATIO = 0.3; // never flatter than this (minor / major axis), so it stays legible
export const ELLIPSE_TAU_S = 0.12; // the ellipse's shape eases over a few frames (no jitter)
export const BAND_TAU_S = 0.25; // the band fading in and out
export const PITCH_W = 58; // the pitch scale's box (room for "+90°" beside the marker)
export const PITCH_H = 96;
export const PITCH_HOLD_MS = 2000; // shown this long after the last drag, pinch or zoom,
export const PITCH_FADE_MS = 400; // then fading out over this
export const ORANGE = '235,110,25';
const rad = (d) => (d * Math.PI) / 180;
const norm = (d) => ((d % 360) + 360) % 360;

const POINTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
/** "275° W": the heading in whole degrees and its nearest of the eight points. */
export function headingText(deg) {
  const d = Math.round(norm(deg)) % 360;
  return `${d}° ${POINTS[Math.round(d / 45) % 8]}`;
}

/**
 * The ground compass's shape: from the screen points [x, y] of its centre (c), d metres east of it (pe) and
 * d metres north (pn), the screen vectors {E, N} a unit east and a unit north step on the rim go to, scaled
 * so the ellipse's major semi-axis is r px. A point on the rim at bearing b: c + sin b E + cos b N. Never
 * flatter than GROUND_MIN_RATIO (stretched across its major axis). null when it cannot be worked out.
 */
export function groundAxes(c, pe, pn, d, r) {
  if (!c || !pe || !pn || !(d > 0)) return null;
  const ex = (pe[0] - c[0]) / d;
  const ey = (pe[1] - c[1]) / d;
  const nx = (pn[0] - c[0]) / d;
  const ny = (pn[1] - c[1]) / d;
  // J = [[ex, nx], [ey, ny]]: its singular values from J Jt = [[a, b], [b, cc]].
  const a = ex * ex + nx * nx;
  const b = ex * ey + nx * ny;
  const cc = ey * ey + ny * ny;
  const det = ex * ny - ey * nx;
  const t = a + cc;
  const l1 = (t + Math.sqrt(Math.max(0, t * t - 4 * det * det))) / 2;
  const s1 = Math.sqrt(l1);
  if (!(s1 > 1e-9) || !Number.isFinite(s1)) return null;
  const s2 = Math.abs(det) / s1;
  if (!(s2 > 1e-9 * s1)) return null;
  let E = [ex, ey];
  let N = [nx, ny];
  if (s2 / s1 < GROUND_MIN_RATIO) {
    // Stretch along the minor axis (perpendicular to the major's screen direction).
    let u = Math.abs(b) > 1e-12 ? [b, l1 - a] : (a >= cc ? [1, 0] : [0, 1]);
    const ul = Math.hypot(u[0], u[1]);
    u = [u[0] / ul, u[1] / ul];
    const v = [-u[1], u[0]];
    const f = GROUND_MIN_RATIO / (s2 / s1);
    const st = (p) => {
      const along = p[0] * v[0] + p[1] * v[1];
      return [p[0] + (f - 1) * along * v[0], p[1] + (f - 1) * along * v[1]];
    };
    E = st(E);
    N = st(N);
  }
  const k = r / s1;
  return { E: [E[0] * k, E[1] * k], N: [N[0] * k, N[1] * k] };
}

/** Ease the compass's shape from prev toward next (ELLIPSE_TAU_S); either may be null. */
export function smoothAxes(prev, next, dtS, tau = ELLIPSE_TAU_S) {
  if (!next) return prev;
  if (!prev || !(dtS > 0)) return next;
  const k = 1 - Math.exp(-dtS / tau);
  const mix = (p, q) => [p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k];
  return { E: mix(prev.E, next.E), N: mix(prev.N, next.N) };
}

/** The rim's point at bearing b (degrees), s times out from the centre [x, y]. */
export function rimPoint(x, y, ax, b, s = 1) {
  const sb = Math.sin(rad(b));
  const cb = Math.cos(rad(b));
  return [x + s * (sb * ax.E[0] + cb * ax.N[0]), y + s * (sb * ax.E[1] + cb * ax.N[1])];
}

/** The ellipse's half width and height on screen (its bounding box about the centre). */
export const ellipseHalf = (ax) => ({ hx: Math.hypot(ax.E[0], ax.N[0]), hy: Math.hypot(ax.E[1], ax.N[1]) });

/**
 * Where the compass's centre goes: p {x, y} (the shutter point, panel px; off frame allowed), kept inside
 * the w x h panel inset by the ellipse's half size (hx, hy) and margin px; behind the camera (p null):
 * toward side (-1 left .. +1 right) on the bottom edge. {x, y, clamped}.
 */
export function clampCentre(p, w, h, { hx, hy }, { margin = 12, side = 0 } = {}) {
  const lo = [hx + margin, hy + margin];
  const hi = [w - hx - margin, h - hy - margin];
  const fit = (v, i) => (lo[i] > hi[i] ? (lo[i] + hi[i]) / 2 : Math.max(lo[i], Math.min(hi[i], v)));
  if (!p) return { x: fit(w / 2 + side * w, 0), y: fit(h * 2, 1), clamped: true };
  const x = fit(p.x, 0);
  const y = fit(p.y, 1);
  return { x, y, clamped: Math.abs(x - p.x) > 0.5 || Math.abs(y - p.y) > 0.5 };
}

/**
 * The band on the rim: what the street view shows about its centre bearing yaw, one screen hfov wide, or
 * the triptych's three (sweep): {from, to} bearings (to - from = its span, at most 360) and the bearings
 * where two screens meet (seams).
 */
export function bandOf({ yaw, hfov, sweep = false }) {
  const hf = Math.max(1, +hfov || 80);
  const span = Math.min(360, sweep ? 3 * hf : hf);
  return { from: yaw - span / 2, to: yaw + span / 2, span, seams: sweep ? [yaw - hf / 2, yaw + hf / 2] : [] };
}

/** The band's strength eased toward target (1 with a street view shown, 0 without) over BAND_TAU_S. */
export function bandAlphaStep(prev, target, dtS, tau = BAND_TAU_S) {
  if (prev == null || !(dtS > 0)) return prev ?? target;
  return prev + (target - prev) * (1 - Math.exp(-dtS / tau));
}

const ellipsePath = (ctx, x, y, ax, b0, b1, step = 4) => {
  ctx.beginPath();
  const n = Math.max(2, Math.ceil(Math.abs(b1 - b0) / step));
  for (let i = 0; i <= n; i += 1) {
    const [px, py] = rimPoint(x, y, ax, b0 + ((b1 - b0) * i) / n);
    if (i) ctx.lineTo(px, py);
    else ctx.moveTo(px, py);
  }
};

/**
 * Draw the ground compass centred at x, y with shape ax ({E, N}): band {from, to, seams, alpha, flash} or
 * null, text (the centre screen's bearing) or null, w the panel's width (the text kept inside it). Returns
 * the box it covers {x, y, w, h} (labels keep off it).
 */
export function drawGroundCompass(ctx, x, y, ax, { band = null, text = null, w = Infinity } = {}) {
  ctx.save();
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  // The rim: thin, white over a soft dark line (no fill).
  ellipsePath(ctx, x, y, ax, 0, 360, 6);
  ctx.closePath();
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0,0,0,0.4)';
  ctx.stroke();
  ctx.lineWidth = 1.25;
  ctx.strokeStyle = 'rgba(255,255,255,0.9)';
  ctx.stroke();
  // N/E/S/W ticks, inward from the rim.
  for (const b of [0, 90, 180, 270]) {
    const p0 = rimPoint(x, y, ax, b, 0.7);
    const p1 = rimPoint(x, y, ax, b, 1);
    ctx.beginPath();
    ctx.moveTo(p0[0], p0[1]);
    ctx.lineTo(p1[0], p1[1]);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(0,0,0,0.4)';
    ctx.stroke();
    ctx.lineWidth = b === 0 ? 1.75 : 1.25;
    ctx.strokeStyle = 'rgba(255,255,255,0.9)';
    ctx.stroke();
  }
  // The band: what the street view shows, along the rim.
  const a = band ? Math.max(0, Math.min(1, band.alpha ?? 1)) : 0;
  if (a > 0.01) {
    const fl = Math.max(0, Math.min(1, band.flash || 0));
    ellipsePath(ctx, x, y, ax, band.from, band.to, 3);
    ctx.lineWidth = 5.5 + 2 * fl;
    ctx.strokeStyle = `rgba(0,0,0,${(0.35 * a).toFixed(3)})`;
    ctx.stroke();
    ctx.lineWidth = 3 + 2 * fl;
    ctx.strokeStyle = `rgba(${ORANGE},${(0.95 * a).toFixed(3)})`;
    ctx.stroke();
    for (const b of band.seams || []) {
      const p0 = rimPoint(x, y, ax, b, 0.8);
      const p1 = rimPoint(x, y, ax, b, 1.2);
      ctx.beginPath();
      ctx.moveTo(p0[0], p0[1]);
      ctx.lineTo(p1[0], p1[1]);
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = `rgba(255,255,255,${(0.9 * a).toFixed(3)})`;
      ctx.stroke();
    }
  }
  // The centre dot.
  ctx.beginPath();
  ctx.arc(x, y, 2.2, 0, Math.PI * 2);
  ctx.fillStyle = `rgb(${ORANGE})`;
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = 'rgba(0,0,0,0.7)';
  ctx.stroke();
  // A small N just outside the rim's north.
  const nl = Math.hypot(ax.N[0], ax.N[1]) || 1;
  const [qx, qy] = rimPoint(x, y, ax, 0);
  const lx = qx + (ax.N[0] / nl) * 8;
  const ly = qy + (ax.N[1] / nl) * 8;
  ctx.font = 'bold 10px Arial, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0,0,0,0.75)';
  ctx.strokeText('N', lx, ly);
  ctx.fillStyle = '#fff';
  ctx.fillText('N', lx, ly);
  const { hx, hy } = ellipseHalf(ax);
  let box = { x: x - hx - 12, y: y - hy - 12, w: 2 * hx + 24, h: 2 * hy + 24 };
  // The bearing beside it, right (else left) of the ellipse.
  if (text) {
    ctx.font = 'bold 11px Arial, sans-serif';
    const tw = ctx.measureText(text)?.width || text.length * 6.5;
    const right = x + hx + 8 + tw <= w - 4;
    const tx = right ? x + hx + 8 : x - hx - 8 - tw;
    ctx.textAlign = 'left';
    ctx.strokeText(text, tx, y);
    ctx.fillText(text, tx, y);
    const x0 = Math.min(box.x, tx - 2);
    const x1 = Math.max(box.x + box.w, tx + tw + 2);
    box = { x: x0, y: box.y, w: x1 - x0, h: box.h };
  }
  ctx.restore();
  return box;
}

/** The pitch scale's strength now: 1 for PITCH_HOLD_MS after the last look gesture, fading to 0 over PITCH_FADE_MS. */
export function pitchAlpha(now, lastT) {
  if (lastT == null) return 0;
  const t = now - lastT;
  if (t <= PITCH_HOLD_MS) return 1;
  return Math.max(0, 1 - (t - PITCH_HOLD_MS) / PITCH_FADE_MS);
}

/** The vertical half-coverage (degrees about the horizon) of a panorama entry: vfovDeg / 2, or 90 for a full sphere. */
export function vcovOf(p) {
  const vf = +p?.vfovDeg;
  return vf > 0 && vf < 179.5 ? vf / 2 : 90;
}

/** The y of pitch p (degrees, up +) on a scale from y0 (+90) to y0 + len (-90). */
export const pitchY = (p, y0, len) => y0 + ((90 - Math.max(-90, Math.min(90, p))) / 180) * len;

/** "+32°" / "−15°" / "0°". */
export function pitchText(p) {
  const d = Math.round(p);
  return d === 0 ? '0°' : `${d > 0 ? '+' : '−'}${Math.abs(d)}°`;
}

/**
 * Where the pitch scale goes (its box {x, y, w, h}, viewport pixels): just above the centre street screen
 * (screen: its rect), centred on it, when there is room above it in the window (minTop) and above is
 * wanted (the triptych), and above what it would cover there (avoid: viewport rects {x, y, w, h}, e.g. the
 * stop's name over the strip); else beside it, right then left, at its vertical middle (a single inset);
 * else inside its right edge.
 */
export function placePitch(screen, { vw, minTop = 0, w = PITCH_W, h = PITCH_H, gap = 6, above: wantAbove = true, avoid = [] }) {
  if (!screen || !(screen.width > 0)) return null;
  const x = Math.round(screen.left + screen.width / 2 - w / 2);
  let above = screen.top - gap - h;
  for (let pass = 0; pass < 4; pass += 1) {
    const hit = avoid.filter((r) => x < r.x + r.w && r.x < x + w && above < r.y + r.h && r.y < above + h);
    if (!hit.length) break;
    above = Math.min(...hit.map((r) => r.y)) - gap - h;
  }
  if (wantAbove && above >= minTop) return { x, y: Math.round(above), w, h, side: 'above' };
  const y = Math.round(Math.max(minTop, screen.top + screen.height / 2 - h / 2));
  if (screen.left + screen.width + gap + w <= vw) return { x: Math.round(screen.left + screen.width + gap), y, w, h, side: 'right' };
  if (screen.left - gap - w >= 0) return { x: Math.round(screen.left - gap - w), y, w, h, side: 'left' };
  return { x: Math.round(screen.left + screen.width - w - gap), y, w, h, side: 'inside' };
}

/**
 * Draw the pitch scale in a canvas box w x h: pitch (degrees, up +), cov the half-coverage about the horizon
 * (90: all of it), alpha its strength.
 */
export function drawPitchScale(ctx, w, h, { pitch, cov = 90, alpha = 1 }) {
  const y0 = 8;
  const len = h - 16;
  const x = 12; // the scale's line
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.fillStyle = 'rgba(0,0,0,0.55)';
  ctx.beginPath();
  ctx.roundRect ? ctx.roundRect(0, 0, w, h, 6) : ctx.rect(0, 0, w, h);
  ctx.fill();
  // The bar: covered in white, the rest grey.
  const yTop = pitchY(cov, y0, len);
  const yBot = pitchY(-cov, y0, len);
  ctx.lineCap = 'butt';
  ctx.lineWidth = 4;
  if (cov < 90) {
    ctx.strokeStyle = 'rgba(140,140,140,0.6)';
    ctx.beginPath();
    ctx.moveTo(x, y0);
    ctx.lineTo(x, yTop);
    ctx.moveTo(x, yBot);
    ctx.lineTo(x, y0 + len);
    ctx.stroke();
  }
  ctx.strokeStyle = 'rgba(255,255,255,0.9)';
  ctx.beginPath();
  ctx.moveTo(x, yTop);
  ctx.lineTo(x, yBot);
  ctx.stroke();
  // Ticks: ±90 and ±45 short, the horizon long and labelled.
  ctx.lineWidth = 1.2;
  for (const p of [90, 45, -45, -90]) {
    const y = pitchY(p, y0, len);
    ctx.beginPath();
    ctx.moveTo(x - 4, y);
    ctx.lineTo(x + 4, y);
    ctx.strokeStyle = Math.abs(p) <= cov ? 'rgba(255,255,255,0.8)' : 'rgba(140,140,140,0.6)';
    ctx.stroke();
  }
  const yh = pitchY(0, y0, len);
  ctx.beginPath();
  ctx.moveTo(x - 7, yh);
  ctx.lineTo(x + 9, yh);
  ctx.lineWidth = 1.6;
  ctx.strokeStyle = '#fff';
  ctx.stroke();
  // The marker at the current pitch, and its value beside it.
  const yp = pitchY(pitch, y0, len);
  ctx.beginPath();
  ctx.moveTo(x + 3, yp);
  ctx.lineTo(x + 10, yp - 5);
  ctx.lineTo(x + 10, yp + 5);
  ctx.closePath();
  ctx.fillStyle = `rgb(${ORANGE})`;
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = '#fff';
  ctx.stroke();
  ctx.font = 'bold 11px Arial, sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  const ty = Math.max(y0 + 5, Math.min(y0 + len - 5, yp));
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0,0,0,0.8)';
  ctx.strokeText(pitchText(pitch), x + 12, ty);
  ctx.fillStyle = '#fff';
  ctx.fillText(pitchText(pitch), x + 12, ty);
  ctx.restore();
}
