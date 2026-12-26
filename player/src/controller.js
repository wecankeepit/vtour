// Journey controller: owns {s, velocity, headingOffset, pitchOffset, paused}
// and advances them on a fixed step. Players only render its state.
import { angleDiffDeg, nextStop, sampleAt } from './rail.js';

export const STEP_S = 1 / 60;
export const SPEED_STEPS = [0, 1, 2, 3, 5, 8, 12, 16, 20];
export const MAX_SPEED = 20;
const ACCEL = 3; // m/s^2 toward the chosen speed
const BRAKE = 1.2; // m/s^2 when easing into a stop dwell
const GAZE_RATE = 1.8; // 1/s exponential approach for dwell gaze turns

export function createController(idx, { startS = 0, speed = 5 } = {}) {
  return {
    idx,
    s: startS,
    velocity: 0,
    targetSpeed: speed, // the cruise speed the traveller chose
    headingOffset: 0,
    pitchOffset: 0,
    perspective: 'air',
    paused: false,
    dwell: null, // {stop, phase: 'approach' | 'hold', since}
    visited: new Set(),
    arrived: false,
    events: [],
    autoResumeSec: null, // test hook: leave a dwell by itself after this many seconds
  };
}

export function speedUp(c) {
  c.targetSpeed = SPEED_STEPS.find((v) => v > c.targetSpeed + 1e-6) ?? MAX_SPEED;
  if (c.paused) c.paused = false;
}

export function speedDown(c) {
  const lower = [...SPEED_STEPS].reverse().find((v) => v < c.targetSpeed - 1e-6);
  c.targetSpeed = lower ?? 0;
}

export function setSpeed(c, v) {
  c.targetSpeed = Math.max(0, Math.min(MAX_SPEED, v));
}

export function togglePause(c) {
  if (c.dwell?.phase === 'hold') return resume(c);
  c.paused = !c.paused;
  return true;
}

/** Leave a stop dwell: mark it visited and head on at the chosen speed. */
export function resume(c) {
  if (!c.dwell) return false;
  c.visited.add(c.dwell.stop.index);
  c.events.push({ type: 'leave', stop: c.dwell.stop, s: c.s });
  c.dwell = null;
  c.paused = false;
  return true;
}

export function resetGaze(c) {
  c.headingOffset = 0;
  c.pitchOffset = 0;
}

export function look(c, dHeading, dPitch) {
  c.headingOffset = ((((c.headingOffset + dHeading) % 360) + 540) % 360) - 180;
  c.pitchOffset = Math.max(-70, Math.min(35, c.pitchOffset + dPitch));
}

export function seek(c, sv) {
  c.s = Math.max(0, Math.min(c.idx.length, sv));
  c.dwell = null;
  c.arrived = c.s >= c.idx.length;
  for (const st of c.idx.stops) if (st.s < c.s - 0.5) c.visited.add(st.index);
}

/** One fixed step of dt seconds. */
export function step(c, dt = STEP_S, now = 0) {
  const { idx } = c;
  if (c.external) {
    // Someone else moves s (the offline connector clock, package/2); the controller keeps the
    // dwell, pause and visited state, and the test hook that leaves a dwell by itself.
    if (c.dwell?.phase === 'hold' && c.autoResumeSec != null && now - c.dwell.since >= c.autoResumeSec) resume(c);
    return;
  }
  if (c.arrived) {
    c.velocity = 0;
    return;
  }
  let target = c.paused ? 0 : c.targetSpeed;

  // Stop dwell: brake so velocity reaches zero at the stop, then hold.
  if (!c.dwell) {
    const st = nextStop(idx, c.s, c.visited);
    if (st && c.targetSpeed > 0) {
      const gap = st.s - c.s;
      const brakeDist = (c.velocity * c.velocity) / (2 * BRAKE) + 1;
      if (gap <= brakeDist) {
        c.dwell = { stop: st, phase: 'approach', since: now };
        c.events.push({ type: 'approach', stop: st, s: c.s });
      }
    }
  }
  if (c.dwell?.phase === 'approach') {
    const gap = Math.max(0, c.dwell.stop.s - c.s);
    target = Math.min(target, Math.sqrt(2 * BRAKE * gap));
    if (gap < 0.3 || (c.velocity < 0.05 && gap < 3)) {
      c.dwell = { ...c.dwell, phase: 'hold', since: now };
      c.velocity = 0;
      c.events.push({ type: 'hold', stop: c.dwell.stop, s: c.s });
    }
  }
  if (c.dwell?.phase === 'hold') {
    target = 0;
    c.velocity = 0;
    // Turn the gaze toward the stop.
    const rail = sampleAt(idx, c.s);
    const want = angleDiffDeg(rail.heading, c.dwell.stop.bearingFromRail ?? rail.heading);
    c.headingOffset += angleDiffDeg(c.headingOffset, want) * Math.min(1, GAZE_RATE * dt);
    if (c.autoResumeSec != null && now - c.dwell.since >= c.autoResumeSec) resume(c);
  } else if (!c.dwell && Math.abs(c.headingOffset) > 0.01 && c.events.at(-1)?.type === 'leave') {
    // After a dwell the gaze drifts back to the direction of travel.
    c.headingOffset -= c.headingOffset * Math.min(1, GAZE_RATE * 0.6 * dt);
  }

  const dv = target - c.velocity;
  const maxDv = (c.dwell?.phase === 'approach' ? Math.max(ACCEL, BRAKE * 2) : ACCEL) * dt;
  c.velocity += Math.max(-maxDv, Math.min(maxDv, dv));
  if (c.dwell?.phase === 'approach') c.velocity = Math.min(c.velocity, target + 0.05);
  c.s += c.velocity * dt;
  if (c.s >= idx.length) {
    c.s = idx.length;
    c.velocity = 0;
    c.arrived = true;
    c.events.push({ type: 'arrive', s: c.s });
  }
}

/** Advance by real elapsed time in fixed steps; returns the number of steps run. */
export function advance(c, elapsedS, nowS) {
  c._acc = (c._acc || 0) + Math.min(elapsedS, 0.25);
  let n = 0;
  while (c._acc >= STEP_S) {
    step(c, STEP_S, nowS);
    c._acc -= STEP_S;
    n += 1;
  }
  return n;
}
