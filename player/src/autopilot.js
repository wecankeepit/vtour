// Autopilot: drives velocity and gaze from a script so an unattended recording
// looks intentional. Cruise at a preset speed, slow before turns (by how much
// the Rail heading changes in the next stretch), lead the gaze into turns, and
// dwell at stops for as long as the narration runs.
import { setSpeed } from './controller.js';
import { angleDiffDeg, sampleAt } from './rail.js';

export const AUTOPILOT = {
  air: { cruise: 8, turn: 3, lookAheadM: 60 },
  street: { cruise: 3, turn: 1.5, lookAheadM: 25 },
};

/** Largest heading change over the next `dist` metres (degrees). */
export function turnAhead(idx, s, dist) {
  const h0 = sampleAt(idx, s).heading;
  let worst = 0;
  for (let d = 10; d <= dist; d += 10) worst = Math.max(worst, Math.abs(angleDiffDeg(h0, sampleAt(idx, s + d).heading)));
  return worst;
}

export function createAutopilot(idx) {
  const st = { on: false, lastTurn: 0 };
  return {
    state: st,
    toggle() {
      st.on = !st.on;
      return st.on;
    },
    /** Called on a timer. `narrationDone` reports whether the stop's narration finished. */
    update(ctrl, narrationDone, resumeStop) {
      if (!st.on) return;
      const p = AUTOPILOT[ctrl.perspective] || AUTOPILOT.air;
      if (ctrl.paused) ctrl.paused = false;
      if (ctrl.dwell?.phase === 'hold') {
        if (narrationDone) resumeStop();
        return;
      }
      const turn = turnAhead(idx, ctrl.s, p.lookAheadM);
      st.lastTurn = turn;
      // Full cruise on straights, down to the turn speed for 90 degrees or more.
      const k = Math.min(1, turn / 90);
      setSpeed(ctrl, p.cruise - (p.cruise - p.turn) * k);
      // Lead the gaze a third of the way into the coming turn.
      if (!ctrl.dwell) {
        const ahead = sampleAt(idx, ctrl.s + p.lookAheadM / 2).heading;
        const want = angleDiffDeg(sampleAt(idx, ctrl.s).heading, ahead) / 3;
        ctrl.headingOffset += (want - ctrl.headingOffset) * 0.08;
      }
    },
  };
}
