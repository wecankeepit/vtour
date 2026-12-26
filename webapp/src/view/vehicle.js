// Ride mode's counterpart of the walker's arm: a light tram cab around the street view. A dashboard
// lip along the bottom, thin windscreen pillars at the sides and a faint glass tint at the top. It
// never moves (no sway in Ride) and fades in and out with the mode and its toggle.

export function drawVehicle(ctx, w, h, visible) {
  if (visible < 0.01) return;
  ctx.save();
  ctx.globalAlpha = Math.min(1, visible);
  // Glass: a faint tint and a soft reflection band at the top.
  const glass = ctx.createLinearGradient(0, 0, 0, h * 0.35);
  glass.addColorStop(0, 'rgba(20,30,40,0.22)');
  glass.addColorStop(1, 'rgba(20,30,40,0)');
  ctx.fillStyle = glass;
  ctx.fillRect(0, 0, w, h * 0.35);
  const refl = ctx.createLinearGradient(w * 0.15, 0, w * 0.55, h * 0.3);
  refl.addColorStop(0, 'rgba(255,255,255,0)');
  refl.addColorStop(0.5, 'rgba(255,255,255,0.05)');
  refl.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = refl;
  ctx.fillRect(0, 0, w, h * 0.3);
  // Pillars: slanted, dark, with a lit inner edge.
  const pw = w * 0.035;
  for (const side of [0, 1]) {
    ctx.beginPath();
    if (side === 0) {
      ctx.moveTo(0, 0);
      ctx.lineTo(pw * 1.6, 0);
      ctx.lineTo(pw, h);
      ctx.lineTo(0, h);
    } else {
      ctx.moveTo(w, 0);
      ctx.lineTo(w - pw * 1.6, 0);
      ctx.lineTo(w - pw, h);
      ctx.lineTo(w, h);
    }
    ctx.closePath();
    ctx.fillStyle = 'rgba(28,31,36,0.92)';
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(side ? w - pw * 1.6 : pw * 1.6, 0);
    ctx.lineTo(side ? w - pw : pw, h);
    ctx.strokeStyle = 'rgba(160,170,180,0.35)';
    ctx.lineWidth = Math.max(1, w * 0.0015);
    ctx.stroke();
  }
  // Dashboard lip: a gently curved dark ledge along the bottom with a soft top highlight.
  const lip = h * 0.085;
  ctx.beginPath();
  ctx.moveTo(0, h);
  ctx.lineTo(0, h - lip * 0.75);
  ctx.quadraticCurveTo(w / 2, h - lip * 1.25, w, h - lip * 0.75);
  ctx.lineTo(w, h);
  ctx.closePath();
  const dash = ctx.createLinearGradient(0, h - lip * 1.2, 0, h);
  dash.addColorStop(0, 'rgba(58,62,70,0.95)');
  dash.addColorStop(0.25, 'rgba(34,37,42,0.97)');
  dash.addColorStop(1, 'rgba(20,22,26,0.98)');
  ctx.fillStyle = dash;
  ctx.fill();
  ctx.beginPath();
  ctx.moveTo(0, h - lip * 0.75);
  ctx.quadraticCurveTo(w / 2, h - lip * 1.25, w, h - lip * 0.75);
  ctx.strokeStyle = 'rgba(190,198,208,0.4)';
  ctx.lineWidth = Math.max(1, h * 0.003);
  ctx.stroke();
  ctx.restore();
}
