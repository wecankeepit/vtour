import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { preloadPlan, pickPano, stepAt } from '../src/tour/preload.js';

// 21 panos 12 m apart (the route's median gap is about 12.8 m), every step with a clip but step 5.
function track() {
  const panos = Array.from({ length: 21 }, (_, i) => ({ i, id: `p${i}`, s: i * 12, lat: 39, lon: -76 + i * 1e-4, heading: 90 }));
  const steps = Array.from({ length: 20 }, (_, i) => ({ i, a: i, b: i + 1, s0: i * 12, s1: i * 12 + 12, gapM: 12,
    clip: i === 5 ? null : `steps/${i}.mp4`, rev: i === 5 ? null : `steps/${i}r.mp4` }));
  return createTrack({ panos, steps, stops: [], clip: { frames: 81, fps: 16 } });
}

test('preload: at a walking ride (6 m/s) the current step and the next one', () => {
  const tr = track();
  const p = preloadPlan(tr, { s: 13, v: 6, dir: 1, loadS: 0.8 });
  assert.deepEqual(p.clips.map((c) => c.i), [1, 2]);
  assert.equal(p.reach, 36, 'through the next step (6 m/s x 2.5 s would end at 28 m)');
  assert.deepEqual(p.panos, [1, 2, 3, 4, 0], 'nearest, ahead through the window and one beyond, one behind');
  assert.deepEqual(p.hi, [], 'a ride: no full-size panos (each is a MB or more)');
  const walk = preloadPlan(tr, { s: 13, v: 1.35, dir: 1, loadS: 0.8 });
  assert.deepEqual(walk.hi, [1, 2], 'walking: full size for the next too');
  const fast = preloadPlan(tr, { s: 13, v: 10, dir: 1, loadS: 0.8 });
  assert.equal(fast.reach, 38, '10 m/s x 2.5 s');
});

test('preload: at 15 m/s with slow loads it skips the steps that cannot be ready in time', () => {
  const tr = track();
  // A load takes 1.5 s; at 15 m/s a 12 m step lasts 0.8 s: the current and the next cannot be shown.
  const p = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 1.5 });
  assert.ok(p.clips.every((c) => c.i >= 4), `skips 2 and 3: ${JSON.stringify(p.clips)}`);
  assert.ok(p.clips.every((c) => c.i !== 5), 'step 5 has no clip');
  assert.ok(p.clips.length <= 2);
  assert.ok(p.clips.every((c) => c.tIn * 15 <= 15 * 2.5 + 12), 'within the window');
  // The window: panos through s + 15 x 2.5 = 62.5 m (pano 5 at 60, 6 at 72 one beyond).
  assert.deepEqual(p.panos, [2, 3, 4, 5, 6, 1]);
  assert.deepEqual(p.hi, [], 'fast: no full-size panos');
  const stop = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 1.5, stopK: 5 });
  assert.deepEqual(stop.hi, [5], 'but the next stop pano, once it is in the window');
  const far = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 1.5, stopK: 15 });
  assert.deepEqual(far.hi, [], 'a stop beyond the window waits');
  // Fast loads: the next step is worth it.
  const q = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 0.2 });
  assert.deepEqual(q.clips.map((c) => c.i), [2, 3]);
});

test('preload: a stop with no panorama of its own (reached on foot) preloads the viewPano it shows', () => {
  const panos = Array.from({ length: 21 }, (_, i) => ({ i, id: `p${i}`, s: i * 12, lat: 39, lon: -76 + i * 1e-4, heading: 90 }));
  const steps = Array.from({ length: 20 }, (_, i) => ({ i, a: i, b: i + 1, s0: i * 12, s1: i * 12 + 12, gapM: 12, clip: `steps/${i}.mp4`, rev: `steps/${i}r.mp4` }));
  // Held at s 58 (its own s: its viewPano, pano 15 at 180 m, sees it from 122 m of route away).
  const stops = [{ i: 0, id: 'scripps', s: 58, pano: null, viewPano: 15, viewHeading: 270, lat: 39, lon: -75.9995 }];
  const tr = createTrack({ panos, steps, stops, clip: { frames: 81, fps: 16 } });
  const st = tr.stops[0];
  assert.equal(st.pano, null);
  assert.equal(st.viewK, 15, 'createTrack sets the panorama it shows');
  assert.equal(st.panoS, 58, 'held at its own s');
  const p = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 1.5, stopK: st.viewK, stopS: st.panoS });
  assert.ok(p.panos.includes(15), `the viewPano loaded though outside the window: ${p.panos}`);
  assert.deepEqual(p.hi, [15], 'at full size, ready for the hold');
  const before = preloadPlan(tr, { s: 25, v: 15, dir: 1, loadS: 1.5, stopK: st.pano });
  assert.deepEqual(before.hi, [], 'the old call (its own pano, null) loaded nothing for it');
  const early = preloadPlan(tr, { s: 0, v: 6, dir: 1, loadS: 0.8, stopK: st.viewK, stopS: st.panoS });
  assert.ok(!early.panos.includes(15) && !early.hi.includes(15), 'a stop beyond the window waits');
  const back = preloadPlan(tr, { s: 90, v: 15, dir: -1, loadS: 1.5, stopK: st.viewK, stopS: st.panoS }); // window down to 52.5
  assert.ok(back.hi.includes(15), 'riding back towards it too');
});

test('preload: riding back walks the window backwards and uses the step behind at a pano', () => {
  const tr = track();
  assert.equal(stepAt(tr, 36, -1), 2, 'at pano 3 going back: the step from 2 to 3');
  const p = preloadPlan(tr, { s: 36, v: -6, dir: -1, loadS: 0.5 });
  assert.deepEqual(p.clips.map((c) => [c.i, c.dir]), [[2, -1], [1, -1]]);
  assert.equal(p.panos[0], 3);
  assert.equal(p.panos[1], 2);
  assert.ok(p.panos.includes(4), 'and one behind (ahead in s)');
});

test('preload: standing still still loads the next step or two (at walking pace) and never more than the slots', () => {
  const tr = track();
  const p = preloadPlan(tr, { s: 24, v: 0, dir: 1, loadS: 0.5 });
  assert.deepEqual(p.clips.map((c) => c.i), [2, 3]);
  const one = preloadPlan(tr, { s: 24, v: 0, dir: 1, loadS: 0.5, slots: 1 });
  assert.equal(one.clips.length, 1);
  // At the route's end nothing beyond it.
  const end = preloadPlan(tr, { s: 240, v: 15, dir: 1, loadS: 0.1 });
  assert.ok(end.clips.every((c) => c.i <= 19));
  assert.ok(end.panos.every((k) => k <= 20));
});

test('fallback: the nearest pano when ready (full size first), else the ready pano nearest to s', () => {
  const tr = track();
  const has = (set) => (k, size) => set.has(`${k}${size}`);
  assert.deepEqual(pickPano(tr, 49, has(new Set(['4hi', '4lo']))), { k: 4, size: 'hi', exact: true });
  assert.deepEqual(pickPano(tr, 49, has(new Set(['4lo', '3hi']))), { k: 4, size: 'lo', exact: true });
  // Pano 4 not loaded: 5 (11 m ahead) beats 3 (13 m behind); 0 (49 m) loses.
  assert.deepEqual(pickPano(tr, 49, has(new Set(['0hi', '3lo', '5lo']))), { k: 5, size: 'lo', exact: false });
  assert.deepEqual(pickPano(tr, 49, has(new Set(['0hi']))), { k: 0, size: 'hi', exact: false }, 'the only one there is');
  assert.equal(pickPano(tr, 49, has(new Set())), null);
  // The stale pano far behind (the bug: pano 3 held from s 67 to s 420) never wins over one near s.
  assert.equal(pickPano(tr, 200, has(new Set(['3hi', '16lo']))).k, 16);
});
