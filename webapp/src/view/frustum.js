// The street view's look, drawn in the drone view (the owner, 2026-11-22, in place of the tourer figure),
// as a flashlight beam on the ground: from the shown panorama's own position (its shutter) along the
// look's yaw, as wide as its horizontal field of view, BEAM_LEN_M long (to an ill-defined horizon), lying
// on the terrain along its rays, its fill and edges fading from BEAM_FILL at the shutter to nothing at the
// far end. Looking up it stays the ground wedge (what a panorama shows near the horizon is far away);
// looking steeply down (the view's upper edge below the horizon) it ends a little past where that edge
// meets the ground. Each new shutter point while riding flashes it white for FLASH_MS. A panorama whose
// north is unknown: its marker only; nothing shown in the street view: a plain marker at the tourer's place.
// Built in metres east and north of the shutter; drawn through a projector (drone.js: the film frame's
// own camera pose and the route's ground). Pure but for the canvas it is given.

export const BEAM_LEN_M = 400; // by eye at Kardamyli's 60-90 m drone heights (2026-11-22)
export const APEX_UP_M = 2.5; // a street-level camera's height
export const BEAM_FILL = 0.3; // the fill's opacity at the shutter, fading to 0 at the far end
export const FLASH_MS = 300; // the capture flash on a new shutter point
export const FLASH_GAP_MS = 250; // at most 4 flashes a second
export const ORANGE = '235,110,25';
const rad = (d) => (d * Math.PI) / 180;

/** The vertical field of view (degrees) of a view hfov wide on a canvas of this aspect (w / h). */
export function vfovOf(hfov, aspect) {
  return (2 * Math.atan(Math.tan(rad(hfov) / 2) / (aspect || 1)) * 180) / Math.PI;
}

/**
 * How far the beam reaches (metres): BEAM_LEN_M, unless the view looks so far down that its upper edge
 * is below the horizon: then where that edge meets the ground (apexUp below the eye), and a quarter more.
 */
export function beamLength({ pitch = 0, vfov, length = BEAM_LEN_M, apexUp = APEX_UP_M }) {
  const top = pitch + vfov / 2;
  if (top >= -0.5) return length;
  const d = apexUp / Math.tan(rad(-top));
  return Math.max(8, Math.min(length, d * 1.25 + 3));
}

/**
 * The beam's two edge rays (left, right as seen along the look) as points [east, north, along] metres
 * from the shutter, n + 1 of them from the shutter out to length, denser near it (where the ground
 * changes most in the frame).
 */
export function beamRays({ yaw, hfov, length = BEAM_LEN_M, n = 24 }) {
  const ray = (bearing) => {
    const b = rad(bearing);
    const out = [];
    for (let i = 0; i <= n; i += 1) {
      const d = length * (i / n) ** 1.5;
      out.push([Math.sin(b) * d, Math.cos(b) * d, d]);
    }
    return out;
  };
  return { left: ray(yaw - hfov / 2), right: ray(yaw + hfov / 2), centre: ray(yaw) };
}

/** The flash's strength now (1 at its start, 0 after FLASH_MS). */
export const flashAlpha = (now, t0) => (t0 == null ? 0 : Math.max(0, 1 - (now - t0) / FLASH_MS));

/**
 * Draw the beam: left and right, the edge rays projected (canvas [x, y] or null where behind the
 * camera; the beam is cut at the first such point), far its centre's far end. A white flash over it at
 * strength flash (0..1). Returns the points drawn.
 */
export function drawBeam(ctx, left, right, far, { flash = 0, dim = 1 } = {}) {
  const cut = (pts) => {
    const i = pts.findIndex((p) => !p);
    return i < 0 ? pts : pts.slice(0, i);
  };
  const L = cut(left);
  const Rr = cut(right);
  if (L.length < 2 || Rr.length < 2) return null;
  const a = L[0];
  const f = far || [(L[L.length - 1][0] + Rr[Rr.length - 1][0]) / 2, (L[L.length - 1][1] + Rr[Rr.length - 1][1]) / 2];
  const grad = (rgb, a0) => {
    const g = ctx.createLinearGradient(a[0], a[1], f[0], f[1]);
    g.addColorStop(0, `rgba(${rgb},${a0})`);
    g.addColorStop(1, `rgba(${rgb},0)`);
    return g;
  };
  const outline = () => {
    ctx.beginPath();
    ctx.moveTo(L[0][0], L[0][1]);
    for (const p of L.slice(1)) ctx.lineTo(p[0], p[1]);
    for (const p of [...Rr].reverse()) ctx.lineTo(p[0], p[1]);
    ctx.closePath();
  };
  const edges = () => {
    ctx.beginPath();
    for (const pts of [L, Rr]) {
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (const p of pts.slice(1)) ctx.lineTo(p[0], p[1]);
    }
  };
  ctx.save();
  ctx.globalAlpha = dim; // half strength where no trusted panorama sets its direction
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  outline();
  ctx.fillStyle = grad(ORANGE, BEAM_FILL);
  ctx.fill();
  edges();
  ctx.lineWidth = 3;
  ctx.strokeStyle = grad('0,0,0', 0.3);
  ctx.stroke();
  ctx.lineWidth = 1.6;
  ctx.strokeStyle = grad(ORANGE, 0.95);
  ctx.stroke();
  if (flash > 0) {
    outline();
    ctx.fillStyle = grad('255,255,255', 0.45 * flash);
    ctx.fill();
    edges();
    ctx.lineWidth = 2;
    ctx.strokeStyle = grad('255,255,255', 0.95 * flash);
    ctx.stroke();
  }
  ctx.restore();
  return { left: L, right: Rr, far: f };
}

export const DOT_R = 3.5; // the apex dot's radius in pixels, whatever the drone's height

/**
 * A small plain dot at (x, y): the cone's apex, the panorama's place (the owner, 2026-11-23: the compass and
 * the pitch scale say where it looks, in place of the eyeball). Orange with a thin dark rim.
 */
export function drawDot(ctx, x, y, { alpha = 1, r = DOT_R } = {}) {
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  ctx.fillStyle = `rgb(${ORANGE})`;
  ctx.fill();
  ctx.lineWidth = 1.2;
  ctx.strokeStyle = 'rgba(0,0,0,0.7)';
  ctx.stroke();
  ctx.restore();
}

/** The compass bearing (degrees) of a unit east, north vector. */
export const bearingOf = ([e, n]) => ((Math.atan2(e, n) * 180) / Math.PI + 360) % 360;
export const YAW_TAU_S = 0.3; // the cone's yaw follows a riding inset's within about this long
/** The smoothed yaw a step dt (s) on from yaw toward target (degrees, the short way round); snap: at once. */
export function smoothYaw(yaw, target, dt, { snap = false, tau = YAW_TAU_S } = {}) {
  if (snap || yaw == null || !Number.isFinite(yaw)) return ((target % 360) + 360) % 360;
  const d = ((((target - yaw) % 360) + 540) % 360) - 180;
  const k = 1 - Math.exp(-Math.max(0, dt) / tau);
  return (((yaw + d * k) % 360) + 360) % 360;
}

/** A plain marker: an orange dot with a white ring. */
export function drawMarker(ctx, x, y, r = 6) {
  ctx.save();
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  ctx.fillStyle = `rgb(${ORANGE})`;
  ctx.strokeStyle = '#fff';
  ctx.lineWidth = 2;
  ctx.fill();
  ctx.stroke();
  ctx.restore();
}
