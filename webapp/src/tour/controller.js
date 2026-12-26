// The tour's motion: Walk (a keystroke a stride of a person's step, or pano to pano; holding keeps
// walking), Ride (a car on rails at
// a chosen speed; space pauses, easing into each stop like the dash-cam connector) and Stopped (look
// around the pano you stand at, then resume either way). Pure and clock-driven: the app calls press /
// release on keys and update(dt) each frame, and draws what view() says. Events (stepStart, arrive,
// stopArrive, stopLeave, end) tell the app when to play narration and preload.

import { angDiff, clamp, smooth, FAR_NEAR_M } from './track.js';
import { speedLadder, defaultRideIdx, offeredSpeeds } from './speeds.js';

export const WALK_PACES = [3, 5, 7, 10, 14]; // pano to pano, m/s of route per step: a step's time is its gap over this
// Ride speeds: the tour's ladder (tour/speeds.js, t.ladder; the owner 2026-11-22: walking 5, slow driving 30,
// fast driving 100, slow airplane 250, fast airplane 900 km/h; backwards walking and slow driving).
export const STEP_S = [0.6, 3.0]; // a step's duration is clamped to this
export const TURN_DPS = 240; // turning to face ahead before moving off
export const LOOK_DPS = 90; // turning to a stop's framing
export const RIDE_ACCEL = 3; // m/s²
export const RIDE_BRAKE = 2; // m/s², braking onto a pano or a stop
export const RIDE_EASE_M = 50; // ride slows over the last 50 m into a stop (connector easeM)
export const SPUR_MPS = 3; // a foot spur (out to a stop off the road and back) is ridden at walking pace
export const RIDE_MIN_SPEED = 1.4; // and no slower than this until the brake takes over
// Faster speeds (the airplanes) get going and ease into a stop in about the same time as a drive, not over
// the same distance: the acceleration, the easing distance and the brake grow with the asked speed.
export const RIDE_REACH_S = 8; // at least RIDE_ACCEL; about this long to reach the asked speed
export const RIDE_EASE_S = 2; // the easing into a stop starts at least this many seconds out
export const rideAccel = (v) => Math.max(RIDE_ACCEL, Math.abs(v) / RIDE_REACH_S);
export const rideEaseM = (v) => Math.max(RIDE_EASE_M, Math.abs(v) * RIDE_EASE_S);
export const rideBrake = (v) => Math.max(RIDE_BRAKE, (v * v) / (2 * rideEaseM(v)));
export const STOP_HOLD_S = 1.5; // ride moves on this long after a stop's narration ends
export const HOLD_GRACE_S = 0.8; // a go press this soon after a held stop's card appeared was meant before it: ignored
export const STRIDE_M = 0.75; // Walk's default step length: one human stride a keystroke
export const STRIDE_RANGE = [0.5, 1.5];
export const STRIDE_HZ = 1.8; // stride mode: strides (footfalls) a second at the default pace
// Stride mode's paces, as multiples of stride x STRIDE_HZ: at 0.75 m about 1.0, 1.35 (a walk, the
// default), 2.0, 3.0 and 4.05 m/s (a run). One pressed stride takes stride / pace, and the bob and
// arm cadence follows the pace, so one bob is always one stride.
export const STRIDE_PACE_X = [0.75, 1, 1.5, 2.2, 3];
export const RUN_X = 3; // Shift (or a second finger during a hold): run at 3x the pace, easing back on release
export const WALK_ACCEL = 8; // m/s²: holding the key, from the first stride up to the pace
export const WALK_BRAKE = 6; // m/s²: letting go, down onto a whole stride from where the hold began
export const DEFAULT_FOV = 80; // the clips' horizontal field of view
export const FOV_RANGE = [30, 110];

const ZERO_LOOK = { yaw: 0, pitch: 0, fov: DEFAULT_FOV };

export function createTour(track, { mode = 'walk', stepMode = 'stride', strideM = STRIDE_M } = {}) {
  const t = {
    track,
    mode: track.droneLed ? 'ride' : mode, // a drone-led tour rides (its far steps are hundreds of metres)
    stepMode, // 'stride' (a keystroke a stride) or 'pano' (a keystroke a pano gap)
    strideM: clamp(strideM, STRIDE_RANGE[0], STRIDE_RANGE[1]),
    s: track.sMin,
    k: 0,
    step: null, // a pano-to-pano step, or a glide onto a pano
    stride: null, // stride mode: {kind: 'press'} one stride, or {kind: 'hold'} walking on at the pace
    strides: 0, // pressed strides so far (the arms alternate)
    lastDir: 1,
    speed: 0, // m/s of route over the last update
    pending: null,
    walkPaceIdx: 2, // pano to pano: WALK_PACES
    stridePaceIdx: 1, // stride: STRIDE_PACE_X
    ladder: speedLadder(track.speeds || offeredSpeeds(null)), // the ride speeds +/− step through (tour/speeds.js)
    rideIdx: 0, // set below: the tour's default speed
    paused: true,
    v: 0,
    brakeTo: null,
    held: { fwd: false, back: false },
    run: false, // Shift held (or a second finger during a hold): walk at RUN_X the pace
    holdDwell: false, // the app holds a stop's dwell (its video card is open) until the person acts
    insetHold: null, // drone-led: held at the inset photo a drag began on ({id, limits}), looking around it
    look: { ...ZERO_LOOK },
    lookTarget: null,
    dwell: null,
    leftStop: null,
    leftT: null, // the tour clock when leftStop was left (stopNav: a previous press just after a stop)
    time: 0, // the tour clock, seconds (update's dt summed)
    spurFree: false, // a speed asked on the foot spur ridden now: its walking-pace cap lifted until back on the road
    events: [],
  };
  t.rideIdx = defaultRideIdx(t.ladder);
  return t;
}

const emit = (t, type, extra = {}) => t.events.push({ type, ...extra });

/** Walk's pace now, m/s: stride mode's from the stride length, pano to pano's from WALK_PACES. */
export const walkPace = (t) => (t.stepMode === 'stride'
  ? t.strideM * STRIDE_HZ * STRIDE_PACE_X[t.stridePaceIdx]
  : WALK_PACES[t.walkPaceIdx]);
/** The asked ride speed, m/s (negative backwards; 0 standing). */
export const rideSpeed = (t) => t.ladder[t.rideIdx].v;
/**
 * Ride at exactly v m/s (tests and checks of the ride's kinematics): the ladder's entry of that speed,
 * or one added for it.
 */
export function setRideMps(t, v) {
  let i = t.ladder.findIndex((x) => x.v === v);
  if (i < 0) {
    t.ladder = [...t.ladder, { key: 'custom', label: `${Math.abs(v)} m/s`, kmh: Math.round(Math.abs(v) * 3.6), mps: Math.abs(v), v, film: 'base' }];
    i = t.ladder.length - 1;
  }
  t.rideIdx = i;
}
/** The asked ride speed's ladder entry ({key, label, kmh, mps, v, film}). */
export const rideEntry = (t) => t.ladder[t.rideIdx];
/** The pace Walk moves at now: the pace, or RUN_X times it while running. */
export const movePace = (t) => walkPace(t) * (t.run ? RUN_X : 1);
/** Whether the run applies now (Shift held while walking). */
export const running = (t) => t.mode === 'walk' && t.run && !!(t.stride || t.step || t.pending);

export function setStepMode(t, stepMode) {
  t.stepMode = stepMode === 'pano' ? 'pano' : 'stride';
}

export function setStride(t, m) {
  t.strideM = clamp(+m || STRIDE_M, STRIDE_RANGE[0], STRIDE_RANGE[1]);
}

/** The pano index t stands on (within 5 cm), or null between panos. */
export function atPano(t) {
  const k = t.track.nearestPano(t.s);
  return Math.abs(t.track.panos[k].s - t.s) < 0.05 ? k : null;
}

function lookIsAhead(t) {
  return Math.abs(t.look.yaw) < 0.5 && Math.abs(t.look.pitch) < 0.5 && Math.abs(t.look.fov - DEFAULT_FOV) < 0.5;
}

/** Ease the look back to straight ahead (R, and before moving off). */
export function faceAhead(t) {
  t.lookTarget = { ...ZERO_LOOK };
}

function stopFraming(t, st) {
  const k = st.viewK ?? st.pano;
  if (k == null) return { ...ZERO_LOOK };
  const p = t.track.panos[k];
  const fwd = p.heading;
  // North unknown (a contributor's photosphere): the image's own centre, level; never a computed bearing.
  if (st.viewTrusted === false) return { yaw: angDiff(fwd, p.centerHeading || 0), pitch: 0, fov: DEFAULT_FOV };
  const h = st.viewHeadingOf !== undefined ? st.viewHeadingOf : st.heading;
  const pitch = st.viewPitchOf !== undefined ? st.viewPitchOf : st.pitch;
  return { yaw: h == null ? 0 : angDiff(fwd, h), pitch: clamp(pitch || 0, -20, 20), fov: DEFAULT_FOV };
}

function enterDwell(t, st) {
  t.dwell = { stop: st.i, t: 0 };
  t.leftStop = null;
  t.lookTarget = stopFraming(t, st);
  emit(t, 'stopArrive', { stop: st.i });
}

function leaveDwell(t) {
  if (!t.dwell) return;
  emit(t, 'stopLeave', { stop: t.dwell.stop });
  t.leftStop = t.dwell.stop;
  t.leftT = t.time;
  t.dwell = null;
}

// --- walk ----------------------------------------------------------------------------------

const isHeld = (t, dir) => (dir > 0 ? t.held.fwd : t.held.back);

/** Pano to pano: from the pano t stands on (or from between two, as stride mode leaves it) to the next one. */
function beginStep(t, dir) {
  const { panos, steps } = t.track;
  const at = atPano(t);
  const toK = at != null ? at + dir : t.track.nextPano(t.s, dir);
  if (toK < 0 || toK >= panos.length || Math.abs(panos[toK].s - t.s) < 1e-6) return false;
  const i = dir > 0 ? toK - 1 : toK;
  const st = steps[i];
  const gap = Math.abs(st.s1 - st.s0) || 1;
  const from = t.s;
  let to = panos[toK].s;
  // A stop held between two panos (its panorama far: tracks.js) ends the step there, walking forward.
  const holdSt = dir > 0 ? t.track.stopAhead(from + 1e-3, +1) : null;
  if (holdSt && holdSt.panoS < to - 1e-6) to = holdSt.panoS;
  const dur = clamp(gap / movePace(t), STEP_S[0] / (t.run ? RUN_X : 1), STEP_S[1]) * Math.min(1, Math.abs(to - from) / gap);
  t.step = { i, dir, t: 0, dur: Math.max(0.2, dur), from, to, toK };
  t.lastDir = dir;
  emit(t, 'stepStart', { step: i, dir });
  return true;
}

/** Where a stride of len metres from s ends: at the route's ends, or (walking forward) at a stop on the way. */
function strideEnd(t, dir, len) {
  const tr = t.track;
  let to = clamp(t.s + dir * len, tr.sMin, tr.sMax);
  let stop = null;
  if (dir > 0) {
    const st = tr.stopAhead(t.s + 1e-3, +1);
    if (st && st.panoS <= to + 1e-9) {
      to = st.panoS;
      stop = st;
    }
  }
  return { to, stop };
}

/** One stride: s moves strideM at the pace (stride / pace seconds), linearly, playing that slice of the step clip. */
function beginStride(t, dir) {
  const { to, stop } = strideEnd(t, dir, t.strideM);
  const d = Math.abs(to - t.s);
  if (d < 1e-6) return false;
  t.stride = { kind: 'press', dir, t: 0, dur: Math.max(0.1, d / movePace(t)), from: t.s, to, stop, n: t.strides };
  t.strides += 1;
  t.lastDir = dir;
  emit(t, 'strideStart', { dir, n: t.stride.n });
  return true;
}

const beginMove = (t, dir) => (t.stepMode === 'stride' ? beginStride(t, dir) : beginStep(t, dir));

function requestMove(t, dir) {
  if (t.step || t.stride || t.pending) return;
  leaveDwell(t);
  const tr = t.track;
  if ((dir > 0 && t.s >= tr.sMax - 1e-6) || (dir < 0 && t.s <= tr.sMin + 1e-6)) {
    emit(t, 'end', { dir });
    return;
  }
  if (!lookIsAhead(t)) {
    t.pending = { dir };
    faceAhead(t);
    return;
  }
  beginMove(t, dir);
}

/** Ends a stride-mode move at t.s: a stop's dwell, or standing (on a pano, or between two). */
function strideHalt(t, stop) {
  t.stride = null;
  t.k = t.track.panoBefore(t.s);
  const at = atPano(t);
  if (at != null) emit(t, 'arrive', { pano: at });
  if (stop) {
    t.s = stop.panoS;
    t.k = t.track.panoBefore(t.s);
    enterDwell(t, stop);
  }
}

function updateStride(t, dt) {
  const tr = t.track;
  const sd = t.stride;
  if (sd.kind === 'press') {
    sd.t += dt;
    const f = Math.min(1, sd.t / sd.dur);
    t.s = sd.from + f * (sd.to - sd.from);
    t.k = tr.panoBefore(t.s);
    if (f < 1) return;
    t.s = sd.to;
    const atEnd = (sd.dir > 0 && t.s >= tr.sMax - 1e-6) || (sd.dir < 0 && t.s <= tr.sMin + 1e-6);
    if (sd.stop || atEnd || !isHeld(t, sd.dir)) {
      strideHalt(t, sd.stop);
      return;
    }
    // Still held: walk on at the pace, from the stride's own speed.
    t.stride = { kind: 'hold', dir: sd.dir, v: Math.abs(sd.to - sd.from) / sd.dur, origin: t.s, until: null };
    return;
  }
  // Holding: on at the pace. Let go: brake onto a whole stride from where the hold began.
  if (isHeld(t, sd.dir)) sd.until = null;
  else if (sd.until == null) {
    const need = (sd.v * sd.v) / (2 * WALK_BRAKE);
    const n = Math.max(1, Math.ceil((Math.abs(t.s - sd.origin) + need) / t.strideM - 1e-9));
    sd.until = sd.origin + sd.dir * n * t.strideM;
  }
  let end = sd.dir > 0 ? tr.sMax : tr.sMin;
  if (sd.until != null) end = sd.dir > 0 ? Math.min(end, sd.until) : Math.max(end, sd.until);
  // The first stop past where the hold began (searching from s itself would lose it in its last mm).
  const st = sd.dir > 0 ? tr.stopAhead(sd.origin + 1e-3, +1) : null;
  const stop = st && st.panoS <= end ? st : null;
  if (stop) end = stop.panoS;
  const rem = (end - t.s) * sd.dir;
  const vmax = Math.max(0.3, Math.sqrt(2 * WALK_BRAKE * Math.max(rem, 0)));
  const target = Math.min(movePace(t), vmax);
  sd.v += clamp(target - sd.v, -2 * WALK_BRAKE * dt, WALK_ACCEL * dt);
  const ds = sd.v * dt;
  if (ds >= rem) {
    t.s = end;
    strideHalt(t, stop);
    return;
  }
  t.s += sd.dir * ds;
  t.k = tr.panoBefore(t.s);
}

function updateWalk(t, dt) {
  if (t.stride) {
    updateStride(t, dt);
    return;
  }
  if (t.step) {
    const st = t.step;
    st.t += dt;
    const f = Math.min(1, st.t / st.dur);
    t.s = st.from + f * (st.to - st.from);
    if (f >= 1) {
      t.s = st.to;
      t.k = Math.abs(t.track.panos[st.toK].s - st.to) < 1e-6 ? st.toK : t.track.panoBefore(st.to);
      t.step = null;
      if (atPano(t) != null) emit(t, 'arrive', { pano: t.k });
      const stop = t.track.stopAt(t.s);
      if (stop && st.dir > 0) enterDwell(t, stop);
      else if (!st.glide && isHeld(t, st.dir)) requestMove(t, st.dir);
    }
  }
}

/**
 * Look around from between two panos (stride mode stands anywhere): glide to the nearest pano
 * first, as Ride's pause does, then the drag looks around it. False when already at one, or moving.
 */
export function glideToPano(t) {
  if (t.mode !== 'walk' || t.step || t.stride || t.pending || atPano(t) != null) return false;
  const tr = t.track;
  const k = tr.nearestPano(t.s);
  const to = tr.panos[k].s;
  const dir = Math.sign(to - t.s);
  t.step = { i: dir > 0 ? k - 1 : k, dir, t: 0, dur: clamp(Math.abs(to - t.s) / walkPace(t), 0.3, STEP_S[1]), from: t.s, to, toK: k,
    glide: true };
  t.lastDir = dir;
  return true;
}

/**
 * The walking gait the view should show: null (still, or gliding), {kind: 'walk'} (the steady gait:
 * holding the key, or a pano-to-pano step) or {kind: 'stride', f, n} (pressed stride n, f 0..1 through it).
 */
export function gaitMotion(t) {
  if (t.mode !== 'walk') return null;
  const sd = t.stride;
  if (sd?.kind === 'press') return { kind: 'stride', f: clamp(sd.t / sd.dur, 0, 1), n: sd.n };
  // Holding: the gait's cycle (two strides, a bob each) at the speed walked now.
  if (sd?.kind === 'hold') return { kind: 'walk', cycleHz: Math.max(sd.v, 0.5) / (2 * t.strideM) };
  if (t.step && !t.step.glide) return { kind: 'walk' };
  return null;
}

// --- ride ----------------------------------------------------------------------------------

/** The step t is in, going dir: its index (the one ahead when exactly at a pano). */
function stepIndex(t, dir) {
  let { i, f } = t.track.locate(t.s);
  if (dir < 0 && f === 0 && i > 0) i -= 1;
  return i;
}
/** Whether t is on a far step (between its two panos, travelling dir). */
export function onFarStep(t, dir = Math.sign(t.v) || t.lastDir || 1) {
  return t.track.isFar(stepIndex(t, dir)) && atPano(t) == null;
}

function updateRide(t, dt) {
  const tr = t.track;
  if (t.dwell) {
    const st = tr.stops.find((x) => x.i === t.dwell.stop);
    if (!t.paused && !t.holdDwell && t.dwell.t >= (st?.narrationS || 4) + STOP_HOLD_S) leaveDwell(t);
    else return;
  }
  if (t.leftStop != null) {
    const st = tr.stops.find((x) => x.i === t.leftStop);
    if (!st || Math.abs(t.s - st.panoS) > 20) t.leftStop = null;
  }
  // Drone-led (the owner, 2026-11-24: "the stopping and restarting should be immediate"): paused, the ride
  // stands where it is that frame (no braking onto a pano: the film holds there too).
  if (tr.droneLed && t.paused) {
    t.v = 0;
    t.brakeTo = null;
    return;
  }
  let vt = t.paused ? 0 : rideSpeed(t);
  // Riding on from a photo held to look around: the hold ends (the look eases ahead before moving off).
  if (vt !== 0 && t.insetHold) t.insetHold = null;
  // Moving off waits for the look to face ahead (the street view is the forward clip); drone-led, it
  // moves off at once and the look eases ahead on the way.
  const fromRest = vt !== 0 && Math.abs(t.v) < 1e-6;
  if (fromRest && !lookIsAhead(t)) {
    if (!t.lookTarget) faceAhead(t);
    if (!tr.droneLed) return;
  }
  // Back on the road from a foot spur: its pace cap returns for the next one.
  if (t.spurFree && !tr.spurAt?.(t.s)) t.spurFree = false;
  // The brake target is chosen afresh each frame: the stop ahead within RIDE_EASE_M (riding
  // forward), or, paused or at speed 0 while still moving, the next pano in the travel direction.
  let stopTarget = null;
  t.brakeTo = null;
  if (vt > 0) {
    const st = tr.stopAhead(t.s + 1e-6, +1);
    const easeM = rideEaseM(vt);
    if (st && st.i !== t.leftStop && st.panoS - t.s < easeM) {
      const d = st.panoS - t.s;
      // A drive eases in over its last RIDE_EASE_M as before; faster (a longer easing) slows at a steady rate
      // all the way in (an airplane's smooth curve would crawl its last 20 m for 14 s).
      const eased = easeM > RIDE_EASE_M ? Math.min(vt, Math.sqrt(2 * rideBrake(vt) * d)) : vt * smooth(d / easeM);
      vt = Math.max(Math.min(vt, RIDE_MIN_SPEED), eased);
      stopTarget = st;
      t.brakeTo = st.panoS;
    }
  }
  // Paused (or at speed 0) while still moving: brake onto the next pano; on a far step (the next pano may
  // be a kilometre on) just slow to a halt where it is.
  if (vt === 0 && Math.abs(t.v) > 1e-6 && !onFarStep(t, Math.sign(t.v))) t.brakeTo = tr.panos[tr.nextPano(t.s, Math.sign(t.v))].s;
  // A foot spur: walking pace inside it, and slowing to walking pace by its near end on the way in;
  // unless a speed was asked on it (+/−, the owner 2026-11-24: the speed controls work throughout).
  if (vt !== 0 && tr.spurs.length && !t.spurFree) {
    const sd = Math.sign(vt);
    let cap = Infinity;
    if (tr.spurAt(t.s)) cap = SPUR_MPS;
    else {
      const ah = tr.spurAhead(t.s, sd);
      if (ah) cap = Math.sqrt(SPUR_MPS * SPUR_MPS + 2 * rideBrake(vt) * Math.max(0, ah.d - 2)); // at walking pace 2 m before it
    }
    if (Math.abs(vt) > cap) vt = sd * cap;
  }
  const dir = Math.sign(t.v || vt);
  let target = vt;
  if (t.brakeTo != null) {
    const rem = (t.brakeTo - t.s) * dir;
    const vmax = Math.max(0.3, Math.sqrt(2 * rideBrake(rideSpeed(t)) * Math.max(rem, 0)));
    // Braking only ever slows: toward the asked speed when easing into a stop, else from the speed now.
    target = dir * Math.min(vt !== 0 ? Math.abs(vt) : Math.max(Math.abs(t.v), 0.3), vmax);
  }
  // Drone-led, a start from rest is at the asked speed at once (the speed's own, eased into a stop or
  // capped on a spur as above); speed changes while moving still ease.
  if (tr.droneLed && fromRest) t.v = target;
  const acc = rideAccel(Math.max(Math.abs(rideSpeed(t)), Math.abs(t.v)));
  const dec = Math.max(acc, rideBrake(Math.max(Math.abs(rideSpeed(t)), Math.abs(t.v))));
  const dv = clamp(target - t.v, -(target * t.v < 0 || Math.abs(target) < Math.abs(t.v) ? dec : acc) * dt,
    (target * t.v < 0 || Math.abs(target) < Math.abs(t.v) ? dec : acc) * dt);
  t.v += dv;
  if (Math.abs(t.v) < 1e-6 && t.brakeTo == null) {
    t.v = 0;
    return;
  }
  const prev = t.s;
  t.s += t.v * dt;
  if (t.brakeTo != null && (t.brakeTo - t.s) * dir <= 0 && (t.brakeTo - prev) * dir >= 0) {
    t.s = t.brakeTo;
    t.v = 0;
    t.brakeTo = null;
    t.k = tr.nearestPano(t.s);
    if (atPano(t) != null) emit(t, 'arrive', { pano: t.k });
    else t.k = tr.panoBefore(t.s);
    // The stop that holds here (at its own s on a drone-led tour, wherever its panorama is).
    const stop = tr.stopAt(t.s);
    if (stop && (stopTarget?.i === stop.i || (dir > 0 && stop.i !== t.leftStop))) enterDwell(t, stop);
    return;
  }
  if (t.s <= tr.sMin || t.s >= tr.sMax) {
    t.s = clamp(t.s, tr.sMin, tr.sMax);
    t.v = 0;
    t.brakeTo = null;
    t.paused = true;
    t.k = tr.nearestPano(t.s);
    emit(t, 'end', { dir });
    emit(t, 'arrive', { pano: t.k });
    return;
  }
  t.k = tr.panoBefore(t.s);
}

// --- shared --------------------------------------------------------------------------------

function updateLook(t, dt) {
  if (!t.lookTarget) return;
  const rate = (t.pending ? TURN_DPS : LOOK_DPS) * dt;
  const L = t.look;
  const T = t.lookTarget;
  const dy = angDiff(L.yaw, T.yaw);
  L.yaw += clamp(dy, -rate, rate);
  L.pitch += clamp(T.pitch - L.pitch, -rate, rate);
  L.fov += clamp(T.fov - L.fov, -rate, rate);
  if (Math.abs(angDiff(L.yaw, T.yaw)) < 0.01 && Math.abs(T.pitch - L.pitch) < 0.01 && Math.abs(T.fov - L.fov) < 0.01) {
    Object.assign(L, T);
    t.lookTarget = null;
    if (t.pending) {
      const { dir } = t.pending;
      t.pending = null;
      beginMove(t, dir);
    }
  }
}

export const MAX_FRAME_S = 1; // a frame advances the tour by its real time up to this (a slow device)
const CATCH_UP_MARGIN_M = 60; // a catch-up across a far step stops this short of its end (easing into a stop)

/**
 * A longer gap than MAX_FRAME_S (a throttled or hidden page): riding across a far step there is nothing
 * to animate through, so the ride jumps on by the distance it would have covered, stopping short of the
 * far step's end (where the stop's easing and the panos take over). Anything else just resumes.
 */
function catchUpFar(t, extraS) {
  if (t.mode !== 'ride' || t.dwell || t.paused || t.brakeTo != null || Math.abs(t.v) < 1e-6) return;
  const dir = Math.sign(t.v);
  if (!onFarStep(t, dir)) return;
  const tr = t.track;
  const st = tr.steps[stepIndex(t, dir)];
  const lo = tr.panos[st.a].s + CATCH_UP_MARGIN_M;
  const hi = tr.panos[st.b].s - CATCH_UP_MARGIN_M;
  const to = t.s + t.v * extraS;
  let s = dir > 0 ? Math.min(to, Math.max(t.s, hi)) : Math.max(to, Math.min(t.s, lo));
  // Never into a foot spur: stop short of the next one (it is walked).
  const ah = tr.spurAhead(t.s, dir);
  if (ah) s = dir > 0 ? Math.min(s, Math.max(t.s, ah.spur.s0 - CATCH_UP_MARGIN_M)) : Math.max(s, Math.min(t.s, ah.spur.s1 + CATCH_UP_MARGIN_M));
  t.s = s;
  t.k = tr.panoBefore(s);
}

/** Advance dt seconds (the frame's real time); returns (and clears) the events since the last update. */
export function update(t, dt) {
  // Wall-clock true at any frame rate: a frame of up to MAX_FRAME_S runs as sub-steps of 1/30 s, so a
  // slow or throttled device still covers the right distance; a longer gap catches up across a far step.
  if (dt > MAX_FRAME_S) catchUpFar(t, dt - MAX_FRAME_S);
  let left = clamp(dt, 0, MAX_FRAME_S);
  const s0 = t.s;
  const total = left;
  while (left > 1e-9) {
    const h = Math.min(left, 1 / 30);
    left -= h;
    t.time += h;
    if (t.dwell) t.dwell.t += h;
    updateLook(t, h);
    if (t.mode === 'walk') updateWalk(t, h);
    else updateRide(t, h);
  }
  if (total > 0) t.speed = Math.abs(t.s - s0) / total;
  const ev = t.events;
  t.events = [];
  return ev;
}

/** Start the tour where it stands: a stop at the starting pano begins with its dwell (narration). */
export function begin(t) {
  const st = t.track.stopAt(t.s);
  if (st && !t.dwell) enterDwell(t, st);
  // Ride: Start plays (it sat paused until space before, 2026-11-23); Walk waits for its first stride.
  else if (t.mode === 'ride') t.paused = false;
}

/** Can the viewer drag to look around now? Only while standing at a pano. */
export function canLook(t) {
  if (t.mode === 'walk') return !t.step && !t.stride && !t.pending && atPano(t) != null;
  // Ride: standing at a pano, or held at a stop (a drone-led stop holds at its own s, its panorama shown
  // all the same: main.js's held view, turned by t.look like any other).
  return Math.abs(t.v) < 1e-6 && t.brakeTo == null && (!!t.dwell || !!t.insetHold || Math.abs(t.track.panos[t.track.nearestPano(t.s)].s - t.s) < 0.05);
}

/**
 * Drone-led (the owner, 2026-11-22): a drag, pinch or zoom begun on the street inset pauses the ride and puts
 * the tourer at once where the photo shown was taken (route position s; a sudden jump is fine; the drone
 * film seeks there: 'jump'), held there to look around it. limits: the photo's coverage when it is not a
 * full sphere ({yc, yh, ph}: its centre's yaw from the look's base, its half widths, degrees), else null.
 * A stop's dwell there ends (the stop is left). Resuming rides on from s, the look first easing ahead.
 */
export function holdAtPhoto(t, s, { id = null, limits = null } = {}) {
  const tr = t.track;
  if (t.dwell) leaveDwell(t);
  t.s = clamp(s, tr.sMin, tr.sMax);
  t.v = 0;
  t.brakeTo = null;
  t.paused = true;
  t.k = tr.panoBefore(t.s);
  t.insetHold = { id, limits };
  t.lookTarget = null;
  clampLook(t);
  emit(t, 'jump', { s: t.s, photo: id });
}

/** Keep a held photo's look within its coverage (a partial panorama); a full sphere is left alone. */
function clampLook(t) {
  const L = t.insetHold?.limits;
  if (!L) return;
  const yMax = Math.max(0, L.yh - t.look.fov / 2);
  const pMax = Math.max(0, L.ph - t.look.fov * 0.3);
  t.look.yaw = L.yc + clamp(angDiff(L.yc, t.look.yaw), -yMax, yMax);
  t.look.pitch = clamp(t.look.pitch, -pMax, pMax);
}

export function dragLook(t, dyaw, dpitch) {
  if (!canLook(t)) return;
  t.lookTarget = null;
  t.look.yaw = (((t.look.yaw + dyaw + 180) % 360) + 360) % 360 - 180;
  t.look.pitch = clamp(t.look.pitch + dpitch, -85, 85);
  clampLook(t);
}

export function zoomLook(t, factor) {
  if (!canLook(t)) return;
  t.lookTarget = null;
  t.look.fov = clamp(t.look.fov * factor, FOV_RANGE[0], FOV_RANGE[1]);
  clampLook(t);
}

export function setMode(t, mode) {
  if (mode === t.mode) return;
  if (t.track.droneLed && mode === 'walk') return; // Ride only: the drone film carries it between stops
  if (mode === 'ride') {
    if (t.step || t.stride) {
      const sd = t.stride;
      t.v = sd ? sd.dir * (sd.kind === 'hold' ? sd.v : Math.abs(sd.to - sd.from) / sd.dur)
        : (t.step.dir * Math.abs(t.step.to - t.step.from)) / t.step.dur;
      t.paused = false;
      t.step = null;
      t.stride = null;
    } else t.paused = true;
    t.pending = null;
  } else {
    // Walk stands at panos: glide to the next one in the travel direction first.
    const dir = Math.sign(t.v) || 1;
    t.pending = null;
    t.brakeTo = null;
    const pano = t.track.panos[t.track.nearestPano(t.s)];
    if (Math.abs(pano.s - t.s) < 0.05) {
      t.k = pano.i ?? t.track.panos.indexOf(pano);
      t.s = pano.s;
    } else {
      const toK = t.track.nextPano(t.s, dir);
      const from = t.s;
      const to = t.track.panos[toK].s;
      t.k = toK - dir;
      const i = dir > 0 ? t.k : toK;
      const speed = Math.max(Math.abs(t.v), walkPace(t));
      t.step = { i, dir, t: 0, dur: clamp(Math.abs(to - from) / speed, 0.2, STEP_S[1]), from, to, toK, glide: true };
      t.lastDir = dir;
    }
    t.v = 0;
  }
  t.mode = mode;
}

export function press(t, key) {
  const fwd = key === 'ArrowUp' || key === 'w' || key === 'W';
  const back = key === 'ArrowDown' || key === 's' || key === 'S';
  const faster = key === '+' || key === '=' || key === 'PageUp';
  const slower = key === '-' || key === '_' || key === 'PageDown';
  if (key === 'r' || key === 'R') return faceAhead(t);
  if (key === 'm' || key === 'M') return setMode(t, t.mode === 'walk' ? 'ride' : 'walk');
  // A stop held for its video card: it waits for the person. A go press (forward, faster, Space) is
  // that person acting, except in the first HOLD_GRACE_S (a press meant before the card was seen);
  // a key already held on arrival never presses again (the app ignores key repeats).
  if (t.holdDwell && t.dwell && (fwd || faster || key === ' ')) {
    if (t.dwell.t < HOLD_GRACE_S) return undefined;
    t.holdDwell = false;
    if (t.mode === 'ride' && key === ' ' && !t.paused) { // Space goes on now, as forward does
      leaveDwell(t);
      return undefined;
    }
  }
  if (key === 'Shift') {
    t.run = true;
    return undefined;
  }
  if (t.mode === 'walk') {
    if (fwd) {
      t.held.fwd = true;
      requestMove(t, +1);
    } else if (back) {
      t.held.back = true;
      requestMove(t, -1);
    } else if (faster || slower) {
      const key = t.stepMode === 'stride' ? 'stridePaceIdx' : 'walkPaceIdx';
      const n = (t.stepMode === 'stride' ? STRIDE_PACE_X : WALK_PACES).length;
      t[key] = clamp(t[key] + (faster ? 1 : -1), 0, n - 1);
    }
    return;
  }
  if (key === ' ') {
    if (t.dwell && t.paused) t.paused = false;
    else t.paused = !t.paused;
    return;
  }
  // On a foot spur the speed controls work too (the owner 2026-11-24): its walking pace is a rung of its own
  // there, between the tour's speeds (spurStep).
  const onSpur = (fwd || faster || back || slower) && !!t.track.spurAt?.(t.s);
  if (fwd || faster) {
    if (t.dwell) leaveDwell(t);
    if (t.paused) {
      t.paused = false;
      if (rideSpeed(t) <= 0) t.rideIdx = t.ladder.findIndex((x) => x.v > 0);
    } else if (!(onSpur && spurStep(t, +1))) t.rideIdx = Math.min(t.rideIdx + 1, t.ladder.length - 1);
    if (onSpur) t.spurFree = true;
  } else if (back || slower) {
    if (t.dwell) leaveDwell(t);
    if (t.paused) {
      t.paused = false;
      if (rideSpeed(t) >= 0) t.rideIdx = Math.max(0, t.ladder.findIndex((x) => x.v === 0) - 1);
    } else if (!(onSpur && spurStep(t, -1))) t.rideIdx = Math.max(t.rideIdx - 1, 0);
  }
}

export function release(t, key) {
  if (key === 'Shift') t.run = false;
  if (key === 'ArrowUp' || key === 'w' || key === 'W') t.held.fwd = false;
  if (key === 'ArrowDown' || key === 's' || key === 'S') t.held.back = false;
}

/**
 * What the street view shows now:
 *   {kind: 'pano', k, yaw, pitch, fov}            standing at pano k (yaw compass, look applied)
 *   {kind: 'clip', i, f, dir, time, rate, still}  in step i (f 0..1 from its pano a to b): the frame at
 *                                                 `time` s of its clip (dir < 0: the reversed clip),
 *                                                 playing at `rate` (0 holds the frame: standing between
 *                                                 two panos, as stride mode can)
 *   {kind: 'cut', ...}                            the same for a step without a clip (the app shows the
 *                                                 nearer pano: the cut comes as f crosses 0.5)
 */
export function view(t) {
  const tr = t.track;
  const walk = t.mode === 'walk';
  const moving = walk ? !!(t.step || t.stride) : Math.abs(t.v) > 1e-6 || t.brakeTo != null;
  const between = !moving && atPano(t) == null;
  if (moving || between) {
    const dir = walk ? (t.step?.dir ?? t.stride?.dir ?? t.lastDir) : Math.sign(t.v) || t.lastDir;
    let { i, f } = tr.locate(t.s);
    if (walk && t.step) {
      i = t.step.i;
      const st = tr.steps[i];
      f = clamp((t.s - st.s0) / (st.s1 - st.s0 || 1), 0, 1);
    } else if (dir < 0 && f === 0 && i > 0) {
      i -= 1;
      f = 1;
    }
    const st = tr.steps[i];
    if (st.far) {
      // Across a far step the drone film carries the ride: the street view shows a pano only within
      // FAR_NEAR_M of one (the one ahead first), else the between-stops card.
      const dA = Math.abs(t.s - tr.panos[st.a].s);
      const dB = Math.abs(tr.panos[st.b].s - t.s);
      const ahead = dir > 0 ? { k: st.b, d: dB } : { k: st.a, d: dA };
      const behind = dir > 0 ? { k: st.a, d: dA } : { k: st.b, d: dB };
      const near = ahead.d <= FAR_NEAR_M ? ahead : behind.d <= FAR_NEAR_M ? behind : null;
      return { kind: 'far', i, f, dir, still: between, near: near ? near.k : null, nearM: near ? near.d : null };
    }
    const time = (dir > 0 ? f : 1 - f) * tr.clipT;
    const rate = between ? 0 : (t.speed * tr.clipT) / Math.max(0.5, Math.abs(st.s1 - st.s0));
    return { kind: st.clip ? 'clip' : 'cut', i, f, dir, time, rate, still: between };
  }
  const k = tr.nearestPano(t.s);
  return { kind: 'pano', k, yaw: (tr.panos[k].heading + t.look.yaw + 360) % 360, pitch: t.look.pitch, fov: t.look.fov };
}

/**
 * Jump to the pano nearest route position s (a click on the minimap's route): standing there, facing
 * ahead, in either mode (Ride paused). A stop's pano begins its dwell (and narration); anywhere else
 * nothing is narrated. Emits 'jump'.
 */
/**
 * A speed step on a foot spur, where its walking pace (SPUR_MPS) is a rung between the tour's speeds:
 * up from walking pace to the speed asked (the ladder's, kept from the road); down to walking pace from
 * the slowest speed above it, and from walking pace to the rung below it (Walking 5 km/h where the tour
 * offers it, else standing). True when it took the step (else the ladder's ordinary step applies).
 */
function spurStep(t, dir) {
  const L = t.ladder;
  const cur = L[t.rideIdx].v;
  const capped = !t.spurFree && cur > SPUR_MPS; // at the walking-pace rung
  if (dir > 0) {
    if (!capped) return false;
    t.spurFree = true;
    return true;
  }
  if (capped) {
    let j = t.rideIdx;
    while (j > 0 && L[j].v >= SPUR_MPS) j -= 1;
    t.rideIdx = j;
    t.spurFree = true;
    return true;
  }
  if (t.spurFree && cur > SPUR_MPS && (L[t.rideIdx - 1]?.v ?? 0) < SPUR_MPS) {
    t.spurFree = false;
    return true;
  }
  return false;
}

/**
 * On a foot spur at its walking pace (no speed asked there yet): the HUD and the ride bar say "walking
 * pace" rather than the ladder's speed.
 */
export function spurPaced(t) {
  return t.mode === 'ride' && !t.spurFree && rideSpeed(t) > SPUR_MPS && !!t.track.spurAt?.(t.s);
}

export const PREV_GRACE_S = 3; // a previous press this soon after leaving a stop goes to the one before it

/**
 * Where the minimap's previous / next stop buttons (and , .) go from here, dir -1 or +1: {kind: 'stop',
 * stop} the next stop ahead along the route (from a stop's hold, the one after it), or the stop behind
 * (at a stop's hold, or within PREV_GRACE_S of leaving one, the one before it, as music players do);
 * before the first stop {kind: 'start'}, after the last {kind: 'end'}; null at that end already.
 */
export function stopNavTarget(t, dir) {
  const tr = t.track;
  const stops = [...tr.stops].sort((a, b) => a.panoS - b.panoS);
  const byI = (i) => stops.find((x) => x.i === i) || null;
  const cur = t.dwell ? byI(t.dwell.stop)
    : t.leftStop != null && t.leftT != null && t.time - t.leftT <= PREV_GRACE_S ? byI(t.leftStop) : null;
  const ref = cur ? cur.panoS : t.s;
  const EPS = 0.5;
  if (dir > 0) {
    const st = stops.find((x) => x.panoS > ref + EPS && (!cur || x.i !== cur.i));
    if (st) return { kind: 'stop', stop: st };
    return t.s < tr.sMax - EPS ? { kind: 'end', s: tr.sMax } : null;
  }
  const st = [...stops].reverse().find((x) => x.panoS < ref - EPS && (!cur || x.i !== cur.i));
  if (st) return { kind: 'stop', stop: st };
  return t.s > tr.sMin + EPS || t.dwell ? { kind: 'start', s: tr.sMin } : null;
}

/**
 * Go to the previous (dir -1) or next (+1) stop (stopNavTarget) and begin its hold as on arriving there;
 * the play state carries over (riding, it rides on after the hold; paused, it stays). Returns the target
 * or null (already at that end).
 */
export function stopNav(t, dir) {
  const to = stopNavTarget(t, dir);
  if (!to) return null;
  const riding = t.mode === 'ride' && !t.paused;
  jumpTo(t, to.kind === 'stop' ? to.stop.panoS : to.s);
  if (to.kind === 'stop' && !t.dwell) {
    // Landed beside it (a pano nearer than its hold point): its hold all the same.
    const st = t.track.stops.find((x) => x.i === to.stop.i);
    t.s = st.panoS;
    enterDwell(t, st);
  }
  t.paused = to.kind === 'end' ? true : !riding;
  return to;
}

export function jumpTo(t, s) {
  t.insetHold = null;
  const tr = t.track;
  let sc = clamp(s, tr.sMin, tr.sMax);
  // A jump onto a stop (within FAR_NEAR_M of where it holds, and nearer than any pano) lands where it
  // holds, and its dwell begins: a drone-led stop away from its panorama is reached at its own s.
  const kp = tr.panos[tr.nearestPano(sc)].s;
  const near = tr.stops.reduce((b, st) => (Math.abs(st.panoS - sc) <= FAR_NEAR_M && Math.abs(st.panoS - sc) < Math.abs(kp - sc)
    && (!b || Math.abs(st.panoS - sc) < Math.abs(b.panoS - sc)) ? st : b), null);
  if (near) sc = near.panoS;
  const k = tr.nearestPano(sc);
  // A drone-led tour lands where it was asked on a far step (the nearest pano may be far off).
  const mid = (tr.droneLed && tr.isFar(tr.locate(sc).i) && Math.abs(tr.panos[k].s - sc) > FAR_NEAR_M)
    || (near && Math.abs(tr.panos[k].s - near.panoS) > 0.05); // a stop held away from any pano
  leaveDwell(t);
  t.step = null;
  t.stride = null;
  t.pending = null;
  t.queuedTap = false;
  t.v = 0;
  t.brakeTo = null;
  t.paused = true;
  t.leftStop = null;
  t.s = mid ? sc : tr.panos[k].s;
  t.k = mid ? tr.panoBefore(sc) : k;
  t.speed = 0;
  t.look = { ...ZERO_LOOK };
  t.lookTarget = null;
  emit(t, 'jump', { pano: mid ? null : k });
  const st = tr.stopAt(t.s);
  if (st) enterDwell(t, st);
  return mid ? null : k;
}

/** Where the drone panel should be: the route position, and the dwell clock at a stop. */
export function syncState(t) {
  return { s: t.s, stop: t.dwell ? t.dwell.stop : null, dwellT: t.dwell ? t.dwell.t : 0 };
}
