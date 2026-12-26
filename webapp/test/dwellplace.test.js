import assert from 'node:assert/strict';
import test from 'node:test';

import { createDroneSync, DWELL_MATCH_M } from '../src/tour/sync.js';

// The published Kardamyli film (2026-11-19): it dwells where the panoramas were, not where the stops
// hold. Its rows (10 a second): cruising along the route, the view-centre at the camera's s, with a
// 10.1 s dwell at each panorama's s: stop 0 at s 1009 (film t 114.3 to 124.4), stop 1 at 3597, stop 2 at
// 9820, stop 3 at 15565, stop 4 at 21149. The tour holds its stops at 580, 3395, 9870, 15425, 20465.
const DWELLS = [1009, 3597, 9820, 15565, 21149];
const HOLDS = [580, 3395, 9870, 15425, 20465];
const FPS = 10;
const V = 1009 / 114.3; // cruise m/s: stop 0's dwell starts at t 114.3

function film(dwells = DWELLS) {
  const phases = ['title', 'cruise', 'approach', 'dwell', 'depart', 'end', 'gap'];
  const columns = ['t', 's', 'lat', 'lon', 'altEll', 'heading', 'pitch', 'roll', 'phase', 'stop', 'sView'];
  const rows = [];
  let s = 0;
  const push = (phase, stop) => rows.push([rows.length / FPS, s, 36.9 + s * 1e-6, 22.2, 300, 0, -30, 0, phases.indexOf(phase), stop, s]);
  for (let k = 0; k <= dwells.length; k += 1) {
    const to = k < dwells.length ? dwells[k] : 23745;
    while (s < to - 1e-9) {
      push('cruise', -1);
      s = Math.min(to, s + V / FPS);
    }
    if (k < dwells.length) for (let f = 0; f < 101; f += 1) push('dwell', k); // 10.1 s
  }
  push('end', -1);
  return { fps: FPS, columns, phases, rows };
}
const holds = (list = HOLDS) => list.map((s, i) => ({ i, s }));

test('the film dwells 202 to 684 m from where the stops hold: none of its dwells is used', () => {
  const sync = createDroneSync(film(), holds(), 0, 23745);
  assert.equal(DWELL_MATCH_M, 20);
  assert.equal(sync.dwells.size, 0);
  assert.deepEqual([...sync.misplaced.values()].map((d) => [Math.round(d.s), d.holdS]), DWELLS.map((s, i) => [s, HOLDS[i]]));
  // Stop 0's dwell is where the CSV says: film t 114.3 to 124.4.
  const d0 = sync.misplaced.get(0);
  assert.ok(Math.abs(d0.j0 / FPS - 114.3) < 0.11 && Math.abs((d0.j1 - 1) / FPS - 124.3) < 0.11, `${d0.j0 / FPS}..${d0.j1 / FPS}`);
});

test('at a hold the film shows the frame for the stop\'s own s, still (no orbit), the camera there', () => {
  const sync = createDroneSync(film(), holds(), 0, 23745);
  for (const [i, s] of HOLDS.entries()) {
    const t0 = sync.droneTime(s, i, 0);
    assert.equal(sync.droneTime(s, i, 3), t0, 'held: the dwell clock does not move it');
    assert.equal(sync.droneTime(s, i, 1e9), t0);
    assert.ok(Math.abs(sync.poseAt(t0).s - s) < V / FPS + 0.5, `stop ${i}: the camera at ${sync.poseAt(t0).s.toFixed(1)} for a hold at ${s}`);
    assert.ok(sync.poseAt(t0).s < DWELLS[i] - 30 || sync.poseAt(t0).s > DWELLS[i] + 30, 'not at the misplaced dwell');
  }
  assert.ok(Math.abs(sync.droneTime(580, 0, 0) - 580 / V) < 0.2, 'stop 0: about t 65.7, not 114.3');
});

test('riding past 1009 the film jumps the misplaced dwell (one seek), never lands in it, and never goes back', () => {
  const sync = createDroneSync(film(), holds(), 0, 23745);
  let prev = sync.droneTime(990);
  let jumps = 0;
  for (let s = 990; s <= 1030; s += 0.05) {
    const t = sync.droneTime(s);
    assert.ok(!(t > 114.3 + 0.15 && t < 124.4 - 0.15), `s ${s.toFixed(2)}: film t ${t.toFixed(2)} inside the dwell`);
    assert.ok(t >= prev - 1e-9, 'never back');
    if (t - prev > 5) jumps += 1;
    prev = t;
  }
  assert.equal(jumps, 1, 'one jump over the 10 s dwell');
  // Elsewhere the film follows the ride smoothly: 1 m of route is about 0.11 s of film.
  const a = sync.droneTime(2000);
  const b = sync.droneTime(2001);
  assert.ok(Math.abs(b - a - 1 / V) < 0.02);
});

test('a dwell flown where its stop holds (within 20 m) is used as before (new films: worker2\'s fixed clock)', () => {
  // Stop 2 holds at 9825 against a dwell at 9820: 5 m.
  const list = [...HOLDS];
  list[2] = 9825;
  const sync = createDroneSync(film(), holds(list), 0, 23745);
  assert.deepEqual([...sync.dwells.keys()], [2]);
  const d = sync.dwells.get(2);
  assert.equal(sync.droneTime(9825, 2, 0), d.j0 / FPS);
  assert.ok(Math.abs(sync.droneTime(9825, 2, 1) - (d.j0 / FPS + 1)) < 1e-9, 'its dwell plays second for second');
  assert.equal(sync.droneTime(9825, 2, 99), (d.j1 - 1) / FPS, 'and holds its last frame');
  // A film flown with its dwells at the stops' s: every dwell used.
  const fixed = createDroneSync(film(HOLDS), holds(), 0, 23745);
  assert.equal(fixed.dwells.size, 5);
  assert.equal(fixed.misplaced.size, 0);
});
