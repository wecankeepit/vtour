import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { createTour, update, press, jumpTo, setStepMode, setRideMps } from '../src/tour/controller.js';
import { nextStopHud, betweenInfo } from '../src/tour/droneled.js';

// The published Kardamyli tour (2026-11-19): each stop's own s against the s of the panorama it points
// to. The tour held every stop at its panorama: the first 429 m past the tower the route passes at 5.6 m.
const PAIRS = [[580, 1009], [3395, 3597], [9870, 9820], [15425, 15565], [20465, 21149]];

function manifest(layout = 'drone-led') {
  const S = [0, ...PAIRS.map((p) => p[1]), 23745];
  const panos = S.map((s, i) => ({ i, id: `k${i}`, s, lat: 36.9 + s * 1e-6, lon: 22.2, heading: 0, file: `panos/${i}.jpg` }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i], far: true, clip: null, rev: null }));
  const stops = PAIRS.map(([s], i) => ({ i, title: `Stop ${i}`, s, pano: i + 1, narrationS: 2 }));
  return { ...(layout ? { layout } : {}), panos, steps, stops, clip: { frames: 81, fps: 16 } };
}

test('a drone-led stop holds at its own s, whatever panorama it points to (the five Kardamyli pairs)', () => {
  const tr = createTrack(manifest());
  assert.deepEqual(tr.stops.map((st) => st.panoS), PAIRS.map((p) => p[0]), 'hold at stop.s');
  assert.deepEqual(tr.stops.map((st) => st.viewS), PAIRS.map((p) => p[1]), 'the panorama it shows');
  assert.deepEqual(tr.stops.map((st) => st.viewK), [1, 2, 3, 4, 5]);
  for (const [s] of PAIRS) assert.equal(tr.stopAt(s)?.s, s);
  assert.equal(tr.stopAt(1009), null, 'no stop holds at the first panorama');
});

test('riding a drone-led tour: arrival, the hold and the dwell at stop.s (580, not 1009)', () => {
  const tr = createTrack(manifest());
  const t = createTour(tr);
  press(t, 'ArrowUp');
  setRideMps(t, 25);
  const arrivals = [];
  for (let k = 0; k < 30 * 300 && arrivals.length < 2; k += 1) {
    for (const e of update(t, 1 / 30)) if (e.type === 'stopArrive') arrivals.push({ stop: e.stop, s: t.s });
  }
  assert.deepEqual(arrivals[0], { stop: 0, s: 580 });
  assert.deepEqual(arrivals[1], { stop: 1, s: 3395 });
  // Held through its dwell where it is.
  const t2 = createTour(tr);
  jumpTo(t2, 600);
  assert.equal(t2.s, 580, 'a jump onto the stop lands at stop.s');
  assert.equal(t2.dwell?.stop, 0);
  for (let k = 0; k < 60; k += 1) update(t2, 1 / 30);
  assert.equal(t2.s, 580);
  // A jump onto its far panorama lands on the panorama (it is not the stop).
  const t3 = createTour(tr);
  assert.equal(jumpTo(t3, 1009), 1);
  assert.equal(t3.dwell, null);
});

test('"next stop ... in N m" and the between card key on stop.s', () => {
  const tr = createTrack(manifest());
  assert.equal(nextStopHud(tr, 100, 1), 'next stop Stop 0 in 480 m');
  assert.equal(nextStopHud(tr, 9000, 1), 'next stop Stop 2 in 870 m');
  assert.equal(betweenInfo(tr, 15000, 1, 10, 6).distM, 425);
  assert.equal(betweenInfo(tr, 20000, 1, 10, 6).distM, 465);
});

test('the street layout cannot hit the same trap: a stop whose panorama is far holds at its own s; a near one at its panorama', () => {
  const tr = createTrack(manifest(null));
  assert.equal(tr.droneLed, false);
  assert.deepEqual(tr.stops.map((st) => st.panoS), [580, 3395, 9870, 15425, 20465], 'every pair is more than 40 m apart (9820 vs 9870: 50 m)');
  // A near panorama (9 m): the street tour stands on it as before; a drone-led one still holds at s.
  const near = manifest(null);
  near.stops[0].s = 1000;
  assert.equal(createTrack(near).stops[0].panoS, 1009);
  const nearLed = manifest();
  nearLed.stops[0].s = 1000;
  assert.equal(createTrack(nearLed).stops[0].panoS, 1000);
  // Walking pano to pano (street): the step from the first panorama ends at the stop held between two.
  const t = createTour(tr, { mode: 'walk', stepMode: 'pano' });
  setStepMode(t, 'pano');
  press(t, 'ArrowUp');
  const ev = [];
  for (let k = 0; k < 30 * 20 && !ev.some((e) => e.type === 'stopArrive'); k += 1) ev.push(...update(t, 1 / 30));
  assert.equal(t.s, 580, 'the walk stops at the stop, not at the panorama 429 m on');
  assert.equal(t.dwell?.stop, 0);
});

test('a stop without a panorama (pano null, as the manifest may soon say) holds at its s; viewPano is shown instead', () => {
  const m = manifest();
  m.stops[0].pano = null;
  m.stops[1].pano = null;
  m.stops[1].viewPano = 3;
  const tr = createTrack(m);
  assert.equal(tr.stops[0].panoS, 580);
  assert.equal(tr.stops[0].viewK, null);
  assert.equal(tr.stops[1].viewK, 3);
  assert.equal(tr.stops[1].panoS, 3395);
  assert.equal(tr.stopAtPano.has(null), false);
});
