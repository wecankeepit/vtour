import assert from 'node:assert/strict';
import test from 'node:test';

import { projectPoint } from '../src/tour/project.js';

// MSFS's own ground along the route (compass option A, 2026-11-24): manifest.ground's ground-<v>.json
// {format 'vtour-sim-ground/1', stepM, dzM (null: no reading)}, dz = MSFS ground minus the route ground.

globalThis.HTMLVideoElement ??= class {};
globalThis.window ??= { devicePixelRatio: 1, innerWidth: 1280 };
const { simDzAt, simGroundOk, createDronePanel, SIM_GROUND_FORMAT } = await import('../src/view/drone.js');

const doc = (dzM, stepM = 50) => ({ format: SIM_GROUND_FORMAT, stepM, dzM });
const near = (a, b, msg) => assert.ok(Math.abs(a - b) < 1e-9, `${msg}: ${a} vs ${b}`);

test('dz: linear between readings at s / stepM', () => {
  const g = doc([0, 10, -4, 2]);
  near(simDzAt(g, 0), 0, 'at the start');
  near(simDzAt(g, 50), 10, 'on a reading');
  near(simDzAt(g, 25), 5, 'half way');
  near(simDzAt(g, 60), 10 + (-14 * 0.2), 'a fifth past');
  near(simDzAt(g, 125), -1, 'between -4 and 2');
});

test('dz: a null reading counts as 0', () => {
  const g = doc([8, null, 8]);
  near(simDzAt(g, 50), 0, 'on the null');
  near(simDzAt(g, 25), 4, 'towards it');
  near(simDzAt(g, 75), 4, 'away from it');
  near(simDzAt(doc([null, 6]), -10), 0, 'a null held before the start');
});

test('dz: the end values are held beyond either end', () => {
  const g = doc([3, 1, 7], 20);
  near(simDzAt(g, -500), 3, 'before the start');
  near(simDzAt(g, 40), 7, 'at the end');
  near(simDzAt(g, 99999), 7, 'past the end');
  near(simDzAt(doc([5]), 300), 5, 'a single reading everywhere');
});

test('dz: 0 with no file, or one that does not check out', () => {
  assert.equal(simDzAt(null, 100), 0);
  assert.equal(simDzAt(undefined, 100), 0);
  for (const bad of [{ ...doc([1, 2]), format: 'other/1' }, doc([1, 2], 0), doc([1, 2], -5), { format: SIM_GROUND_FORMAT, stepM: 50 },
    doc('12'), doc([]), { ...doc([1, 2]), stepM: 'x' }]) {
    assert.equal(simGroundOk(bad), false, JSON.stringify(bad));
    assert.equal(simDzAt(bad, 25), 0, JSON.stringify(bad));
  }
  assert.equal(simGroundOk(doc([1, null])), true);
  assert.equal(simDzAt(doc([1, 2]), NaN), 0, 'no s');
});

// The panel: the ground under s is the route ground + dz, and the stop anchor moves with it.
const POSE = { t: 0, lat: 36.9, lon: 22.2, alt: 120, heading: 0, pitch: -30, roll: 0 };
const ROUTE = [[0, 36.9005, 22.2, 10], [1000, 36.909, 22.2, 30]];

function panel() {
  const ctx = new Proxy({}, { get: (o, k) => (k in o ? o[k] : () => ({ width: 10 })), set: (o, k, v) => { o[k] = v; return true; } });
  const canvas = { clientWidth: 960, clientHeight: 540, width: 0, height: 0, getContext: () => ctx };
  const video = { style: {}, currentTime: 0, readyState: 4 };
  return createDronePanel(video, canvas, { sync: { poseAt: () => POSE }, route: ROUTE, hfov: 80 });
}

test('panel: groundAt adds dz; setGround refuses a bad file; points move with it', () => {
  const d = panel();
  near(d.groundAt(500), 20, 'route ground alone');
  assert.equal(d.setGround({ format: 'x' }), false);
  near(d.groundAt(500), 20, 'refused: the route ground stands');
  assert.equal(d.setGround(doc([-6, -6, -6], 500)), true);
  near(d.groundAt(500), 14, 'route ground + dz');
  const at = ROUTE[0][1] + (ROUTE[1][1] - ROUTE[0][1]) * 0.5;
  d.draw(500, { lat: at, lon: 22.2 }, 'ride', { look: null });
  const p = d.placePoint(at, 22.2, 500);
  const want = projectPoint(POSE, at, 22.2, 14, 80, 960 / 540);
  assert.ok(p && !p.behind);
  near(p.x, want.x * 960, 'x on the sim ground');
  near(p.y, want.y * 540, 'y on the sim ground');
  const flat = projectPoint(POSE, at, 22.2, 20, 80, 960 / 540);
  assert.ok(Math.abs(flat.y * 540 - p.y) > 1, 'a 6 m drop moves the point on screen');
  const r = d.restPoint(0, { lat: at, lon: 22.2 }, 500, null);
  near(r.anchor.y, want.y * 540, 'restPoint on the sim ground too');
  d.setGround(null);
  near(d.groundAt(500), 20, 'cleared');
});
