// Walking gait for Walk mode: a gentle head bob and sway, and the arms' swing, in rhythm with the
// footfalls. Pure. Two shapes:
//   - the steady gait (holding the key, or a pano-to-pano step): the phase only advances while
//     walking, and the amplitude eases in when walking starts and out when it ends;
//   - a pressed stride (stride mode, one keystroke): exactly one bob and one arm swing over the
//     stride, zero at both ends, the right arm on even strides and the left on odd ones.
// Standing still is perfectly still (motion comfort).

export const GAIT = {
  cadenceHz: 1.8, // head-bob cycles a second (a cycle = two footfalls) unless the motion gives its own
  easeS: 0.35, // amplitude ease in and out
  bobPx: 6, // vertical bob at amplitude 1, in 1080p pixels
  swayPx: 5, // lateral sway
  rollDeg: 0.6, // head roll with the sway
  armDeg: 16, // arm swing either side of its rest angle
};

export function createGait() {
  return { phase: 0, amp: 0, press: null };
}

/**
 * Advance the gait by dt seconds. motion: null or false (still), true or {kind: 'walk', cycleHz?}
 * (the steady gait; cycleHz its cycles a second, two footfalls each, else cfg.cadenceHz), or
 * {kind: 'stride', f, n} (pressed stride n, f 0..1 through it; tour/controller.js gaitMotion).
 */
export function stepGait(g, dt, motion, cfg = GAIT) {
  const walking = motion === true || motion?.kind === 'walk';
  g.press = motion?.kind === 'stride' ? { f: motion.f, n: motion.n } : null;
  const hz = motion?.cycleHz ?? cfg.cadenceHz;
  if (walking) g.phase = (g.phase + 2 * Math.PI * hz * dt) % (2 * Math.PI);
  const target = walking ? 1 : 0;
  const k = Math.min(1, dt / cfg.easeS);
  g.amp += (target - g.amp) * k;
  if (Math.abs(g.amp) < 1e-4) g.amp = 0;
  return g;
}

/**
 * The offsets for the view at amplitude settings sway (0..2, 0 = off) and arm (0..2, 0 = off):
 * {dx, dy, roll} for the camera (pixels at 1080p and degrees) and arm (degrees: positive swings the
 * right hand forward, negative the left). Steady gait: head bob twice per stride (one per footfall),
 * sway and the arms once. A pressed stride: one bob, one sway to a side and one arm, each a single
 * sine hump over the stride.
 */
export function gaitOffsets(g, sway = 1, arm = 1, cfg = GAIT) {
  const a = g.amp;
  const o = {
    dx: cfg.swayPx * sway * a * Math.sin(g.phase),
    dy: -cfg.bobPx * sway * a * Math.abs(Math.sin(g.phase)) + 0.5 * cfg.bobPx * sway * a,
    roll: cfg.rollDeg * sway * a * Math.sin(g.phase),
    arm: cfg.armDeg * arm * a * Math.sin(g.phase + Math.PI),
    armVisible: arm > 0 ? a : 0,
  };
  if (g.press) {
    const e = Math.sin(Math.PI * Math.min(1, Math.max(0, g.press.f)));
    const side = g.press.n % 2 === 0 ? 1 : -1;
    o.dx += -cfg.swayPx * sway * side * e * 0.6;
    o.dy += -cfg.bobPx * sway * e * 0.6;
    o.roll += -cfg.rollDeg * sway * side * e;
    o.arm += side * cfg.armDeg * arm * e;
    if (arm > 0) o.armVisible = Math.max(o.armVisible, e);
  }
  return o;
}
