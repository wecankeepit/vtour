import assert from 'node:assert/strict';
import test from 'node:test';

import { STEP_S, createController, resume, setSpeed, speedDown, speedUp, step } from './controller.js';
import { indexRail, sampleAt } from './rail.js';

function straightRail(lengthM, stops = []) {
  const samples = [];
  for (let s = 0; s <= lengthM; s += 5) {
    samples.push({ s, lat: 39.28 + s / 111195, lon: -76.6, heading: 0, groundM: 5, groundEllM: -28 });
  }
  return indexRail({ title: 't', samples, stops, heightDatum: { geoidOffsetM: -33 } });
}

function run(c, seconds, nowStart = 0) {
  let now = nowStart;
  for (let i = 0; i < seconds / STEP_S; i += 1) {
    now += STEP_S;
    step(c, STEP_S, now);
  }
  return now;
}

test('interpolates position and ground by s', () => {
  const idx = straightRail(100);
  const p = sampleAt(idx, 52.5);
  assert.ok(Math.abs(p.lat - (39.28 + 52.5 / 111195)) < 1e-9);
  assert.equal(p.groundEllM, -28);
});

test('speed steps stay within 0 to 20 m/s', () => {
  const c = createController(straightRail(100), { speed: 0 });
  for (let i = 0; i < 20; i += 1) speedUp(c);
  assert.equal(c.targetSpeed, 20);
  for (let i = 0; i < 20; i += 1) speedDown(c);
  assert.equal(c.targetSpeed, 0);
});

test('reaches 20 m/s and stops at the end of the rail', () => {
  const c = createController(straightRail(2000), { speed: 20 });
  run(c, 20);
  assert.ok(c.velocity > 19.9, `velocity ${c.velocity}`);
  run(c, 120);
  assert.ok(c.arrived);
  assert.equal(c.s, c.idx.length);
});

test('eases to zero at a stop, holds, turns the gaze, then resumes', () => {
  const stop = { id: 'a', title: 'A', s: 500, bearingFromRail: 90 };
  const c = createController(straightRail(2000, [stop]), { speed: 12 });
  let now = 0;
  while (c.dwell?.phase !== 'hold' && now < 120) now = run(c, 0.5, now);
  assert.equal(c.dwell.phase, 'hold');
  assert.ok(Math.abs(c.s - 500) < 1.5, `stopped at ${c.s}`);
  now = run(c, 4, now);
  assert.ok(c.headingOffset > 80, `gaze ${c.headingOffset}`);
  assert.equal(c.velocity, 0);
  resume(c);
  run(c, 10, now);
  assert.ok(c.s > 520 && c.velocity > 5);
  assert.ok(c.visited.has(0));
});

test('setSpeed clamps', () => {
  const c = createController(straightRail(100));
  setSpeed(c, 99);
  assert.equal(c.targetSpeed, 20);
});
