import assert from 'node:assert/strict';
import test from 'node:test';

import { spareStep, FILM_LEAD_S } from '../src/tour/films.js';

// A speed switch waiting: the place moves through the new film at vel film seconds a second; the frame
// loop runs every dtS; the spare starts somewhere and is sought (at once, paused) when spareStep says so.
// Returns the loop steps until the swap and how far the swapped frame was from the place.
function simulate({ dtS, vel = 1, fps = 60, start = 0, cur = 3, maxSteps = 600 }) {
  const frame = 1 / fps;
  let want = start;
  let spare = cur;
  let seeks = 0;
  for (let k = 0; k < maxSteps; k += 1) {
    want += vel * dtS;
    const st = spareStep({ cur: spare, want, vel, dtS, frame });
    if (st.action === 'swap') return { steps: k + 1, off: spare - want, seeks };
    if (st.action === 'seek') {
      spare = st.to;
      seeks += 1;
    }
  }
  return { steps: null, off: null, seeks };
}

test('the speed film swaps in at 60 fps within a frame of the place, as before', () => {
  const r = simulate({ dtS: 1 / 60, vel: 1, fps: 60 });
  assert.ok(r.steps != null, 'swapped');
  assert.ok(r.steps <= Math.ceil(FILM_LEAD_S * 60) + 3, `about the lead later: ${r.steps} frames`);
  assert.ok(Math.abs(r.off) <= 1 / 60 + 1e-9, `within a frame: ${r.off}`);
  assert.equal(r.seeks, 1, 'one seek to wait ahead, then met');
  // At 30 fps film frames and a 60 Hz loop, and riding fast (2.8 film s a second).
  const fast = simulate({ dtS: 1 / 60, vel: 2.8, fps: 30 });
  assert.ok(fast.steps != null && Math.abs(fast.off) <= 2.8 / 60 + 1e-9, JSON.stringify(fast));
});

test('a throttled frame loop (1 fps) still swaps instead of passing the waiting frame and seeking forever', () => {
  const r = simulate({ dtS: 1, vel: 1, fps: 60 });
  assert.ok(r.steps != null && r.steps <= 3, `swapped within a few steps: ${JSON.stringify(r)}`);
  assert.ok(Math.abs(r.off) <= 1 + 1e-9, 'within one loop step of the place');
  // The old rule (within a frame only) at 1 fps: never.
  const old = (cur, want) => cur - want <= 1 / 120 && cur - want >= -1 / 60;
  let want = 0;
  let spare = FILM_LEAD_S;
  let met = false;
  for (let k = 0; k < 120 && !met; k += 1) {
    want += 1;
    if (old(spare, want)) met = true;
    else if (spare - want < -1 / 60) spare = want + FILM_LEAD_S;
  }
  assert.equal(met, false, 'the old window missed every time at 1 fps');
  // Uneven loops (20 fps, 4 fps) and backwards riding swap too.
  for (const dtS of [1 / 20, 1 / 4, 0.5]) {
    const u = simulate({ dtS, vel: 1.5, fps: 60 });
    assert.ok(u.steps != null && Math.abs(u.off) <= Math.max(1 / 60, 1.5 * dtS) + 1e-9, `${dtS}: ${JSON.stringify(u)}`);
  }
  const back = simulate({ dtS: 1, vel: -1, fps: 60, start: 100, cur: 90 });
  assert.ok(back.steps != null && Math.abs(back.off) <= 1 + 1e-9, JSON.stringify(back));
});

test('standing still: the spare is sought to the place and swapped within a frame', () => {
  assert.deepEqual(spareStep({ cur: 10, want: 10.005, vel: 0, dtS: 1, frame: 1 / 60 }), { action: 'swap' });
  assert.deepEqual(spareStep({ cur: 12, want: 10, vel: 0, dtS: 1, frame: 1 / 60 }), { action: 'seek', to: 10 });
  assert.deepEqual(spareStep({ cur: 10, want: 10, vel: 0, dtS: 1, frame: 1 / 60, ready: false }), { action: 'wait' });
});
