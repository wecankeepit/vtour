import assert from 'node:assert/strict';
import test from 'node:test';

import { advanceClock, blurMix, createClock, rateAt, seekPano, viewAt } from './connector.js';

const panos = [
  { s: 0, ease: 0, heading: 90 },
  { s: 10, ease: 0.5, heading: 90, easeStop: null },
  { s: 20, ease: 1, heading: 100 },
  { s: 30, ease: 1, heading: 110 },
  { s: 40, ease: 0.5, heading: 120, easeStop: 0 },
  { s: 50, ease: 0, heading: 120, easeStop: 0 },
];

test('rate eases to minRate at a stop and never above the asked rate', () => {
  assert.equal(rateAt(panos[2], 12), 12);
  assert.equal(rateAt(panos[0], 12), 5);
  assert.equal(rateAt(panos[1], 12), 8.5);
  assert.equal(rateAt(panos[0], 3), 3); // asked below minRate: minRate follows it down
});

test('blur mixes in with the rate', () => {
  assert.equal(blurMix(5), 0);
  assert.equal(blurMix(12), 1);
  assert.equal(blurMix(20), 1);
  assert.ok(Math.abs(blurMix(8.5) - 0.5) < 1e-9);
});

test('the look eases onto the stop and the field of view narrows to the dwell', () => {
  const look = () => 200;
  assert.equal(viewAt(panos, 2, look).yaw, 100);
  assert.equal(viewAt(panos, 2, look).fov, 112.3);
  assert.equal(viewAt(panos, 5, look).yaw, 200);
  assert.equal(viewAt(panos, 5, look).fov, 80);
  const mid = viewAt(panos, 4, look);
  assert.ok(mid.yaw > 120 && mid.yaw < 200 && mid.fov < 112.3 && mid.fov > 80);
});

test('the clock cuts at 1/rate and a rate change only re-times the panos to come', () => {
  const c = createClock(panos);
  seekPano(c, 2);
  c.rate = 12;
  c.holdLeft = 1 / 12;
  let r = advanceClock(c, 0.05, { rate: 12 });
  assert.equal(r.cuts, 0);
  r = advanceClock(c, 0.04, { rate: 4 }); // the current hold ends; pano 3 is held 1/4 s
  assert.equal(r.cuts, 1);
  assert.equal(c.k, 3);
  assert.ok(Math.abs(c.holdLeft - (1 / 12 - 0.09 + 0.25)) < 1e-9);
});

test('the clock halts on a stop pano and stalls on an unready texture', () => {
  const c = createClock(panos);
  seekPano(c, 3);
  const r = advanceClock(c, 10, { rate: 12, stopAt: (k) => k === 5 });
  assert.equal(r.stopped, 5);
  assert.equal(c.k, 5);
  const d = createClock(panos);
  seekPano(d, 2);
  advanceClock(d, 10, { rate: 12, ready: (k) => k < 4 });
  assert.equal(d.k, 3);
  assert.equal(d.stalls, 1);
});
