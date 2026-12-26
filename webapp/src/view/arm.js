// The walker's own arms, as you would see them: on each forward swing a hand rises into the
// bottom of the view (the right one right of centre, clear of the minimap; the left mirrored),
// fingers relaxed and pointing ahead, foreshortened; on the back swing it drops out of sight. Stylised flat shapes with soft shading,
// partly translucent, in step with the gait (tour/gait.js). Off, or standing still, nothing shows.

const rad = (d) => (d * Math.PI) / 180;

import { drawVehicle } from './vehicle.js';

export function drawArm(canvas, swingDeg, visible, armDeg = 16, vehicle = 0) {
  const ctx = canvas.getContext('2d');
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  drawVehicle(ctx, w, h, vehicle);
  if (visible < 0.01) return;
  // Forward swing 1 .. back swing -1 (swingDeg already carries the amplitude setting): the right
  // hand swings with it, the left against it.
  const f = Math.max(-1.6, Math.min(1.6, swingDeg / armDeg));
  drawHand(ctx, w, h, f, visible, 1);
  drawHand(ctx, w, h, -f, visible, -1);
}

function drawHand(ctx, w, h, f, visible, side) {
  const rise = Math.max(0, (f + 0.25) / 1.25);
  if (rise <= 0) return;
  const S = h * 0.2; // hand length at full rise
  const x = w * 0.5 + side * (w * 0.19 + h * 0.03 * f);
  const y = h * (1.04 - 0.17 * Math.min(rise, 1.3) * visible);
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(side, 1); // the left hand is the right one mirrored
  ctx.rotate(rad(-28 + 7 * f)); // fingers toward the road ahead and in
  ctx.globalAlpha = 0.9 * Math.min(1, visible * 1.5);
  ctx.shadowColor = 'rgba(0,0,0,0.3)';
  ctx.shadowBlur = h * 0.015;
  // Sleeve cuff, entering from below.
  const cw = S * 0.62;
  const sleeve = ctx.createLinearGradient(-cw / 2, 0, cw / 2, 0);
  sleeve.addColorStop(0, '#262a31');
  sleeve.addColorStop(0.5, '#454c58');
  sleeve.addColorStop(1, '#23272e');
  ctx.fillStyle = sleeve;
  ctx.beginPath();
  ctx.moveTo(-cw * 0.55, S * 1.2);
  ctx.lineTo(-cw * 0.5, S * 0.12);
  ctx.quadraticCurveTo(0, S * 0.02, cw * 0.5, S * 0.12);
  ctx.lineTo(cw * 0.6, S * 1.2);
  ctx.closePath();
  ctx.fill();
  ctx.shadowBlur = 0;
  // Hand, seen from above and behind: the back of the hand narrowing to relaxed fingers held
  // together, tips curling down (darker), thumb along the inner side.
  const skin = ctx.createLinearGradient(0, S * 0.1, 0, -S * 0.95);
  skin.addColorStop(0, '#a37a5f');
  skin.addColorStop(0.55, '#c99f82');
  skin.addColorStop(1, '#b58b6e');
  ctx.fillStyle = skin;
  const hb = S * 0.5; // back of hand width
  const ft = S * 0.34; // finger block width at the tips
  ctx.beginPath();
  ctx.moveTo(-hb * 0.48, S * 0.12);
  ctx.bezierCurveTo(-hb * 0.62, -S * 0.25, -ft * 0.62, -S * 0.62, -ft * 0.45, -S * 0.86);
  ctx.quadraticCurveTo(0, -S * 1.0, ft * 0.45, -S * 0.86);
  ctx.bezierCurveTo(ft * 0.62, -S * 0.6, hb * 0.6, -S * 0.25, hb * 0.48, S * 0.12);
  ctx.closePath();
  ctx.fill();
  // Thumb.
  ctx.beginPath();
  ctx.ellipse(-hb * 0.55, -S * 0.18, S * 0.07, S * 0.2, rad(18), 0, Math.PI * 2);
  ctx.fill();
  // Finger separations and knuckles, faint.
  ctx.strokeStyle = 'rgba(95,62,45,0.35)';
  ctx.lineWidth = Math.max(1, S * 0.012);
  for (const k of [-0.33, 0, 0.33]) {
    ctx.beginPath();
    ctx.moveTo(k * ft, -S * 0.9 + Math.abs(k) * S * 0.08);
    ctx.lineTo(k * hb * 0.8, -S * 0.5);
    ctx.stroke();
  }
  ctx.beginPath();
  ctx.moveTo(-hb * 0.42, -S * 0.42);
  ctx.quadraticCurveTo(0, -S * 0.5, hb * 0.42, -S * 0.42);
  ctx.stroke();
  // Nail-side shading at the tips (the fingers curl away).
  const tip = ctx.createLinearGradient(0, -S * 0.98, 0, -S * 0.78);
  tip.addColorStop(0, 'rgba(80,52,38,0.45)');
  tip.addColorStop(1, 'rgba(80,52,38,0)');
  ctx.fillStyle = tip;
  ctx.beginPath();
  ctx.moveTo(-ft * 0.5, -S * 0.8);
  ctx.quadraticCurveTo(0, -S * 1.02, ft * 0.5, -S * 0.8);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}
