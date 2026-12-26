import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import { createTour, update, press, jumpTo, begin, stopNav, stopNavTarget, spurPaced, PREV_GRACE_S, SPUR_MPS } from '../src/tour/controller.js';
import { ladderIdx } from '../src/tour/speeds.js';
import { rideStatus } from '../src/input/controls.js';

// The owner, 2026-11-24, after watching LA: pause and resume at once; the speed controls on foot spurs; the
// minimap's previous / play / next stop controls.

// A drone-led route like LA's start: the road to s 806, a foot spur out to Scripps College (held at its
// standing point s 940) and back to the road (s 1074); then two more stops and the end at 5000.
function manifest({ spur = true } = {}) {
  const S = [0, 10, 20, 2990, 3000, 3010, 4990, 5000];
  const panos = S.map((s, i) => ({ i, id: `p${i}`, s, lat: 34.1 + s / 111320, lon: -117.7, heading: 0, file: `p/${i}.jpg` }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i], ...(s1 - S[i] > 60 ? { far: true, clip: null } : { clip: `c/${i}.mp4` }) }));
  const stops = [
    { i: 0, title: 'Scripps College', s: 940, pano: null, viewPano: 1, narrationS: 2, approach: spur ? 'spur' : 'road', spurM: 134, reachM: 0, standLat: 34.1 + 940 / 111320, standLon: -117.7 },
    { i: 1, title: 'Route 66', s: 3000, pano: 4, narrationS: 2, approach: 'road' },
    { i: 2, title: 'Irwindale', s: 4000, pano: null, viewPano: 6, narrationS: 2, approach: 'road' },
  ];
  return { layout: 'drone-led', panos, steps, stops, spurs: spur ? [{ s0: 806, s1: 1074, stopId: 'st-scripps', mode: 'foot' }] : [], clip: { frames: 81, fps: 16 } };
}
const H = 1 / 60;
const run = (t, sec) => { for (let k = 0; k < sec / H; k += 1) update(t, H); };
const riding = (key, at = 1500) => {
  const t = createTour(createTrack(manifest()));
  jumpTo(t, at);
  t.rideIdx = ladderIdx(t.ladder, key, 1);
  t.paused = false;
  run(t, 0.5);
  return t;
};

test('pause stands at once and resume moves at the asked speed at once, at 30 and at 100 km/h (drone-led)', () => {
  for (const [key, v] of [['slowDrive', 8.333], ['fastDrive', 27.778]]) {
    const t = riding(key);
    assert.ok(Math.abs(t.v - v) < 0.01, `${key} riding at ${t.v}`);
    press(t, ' ');
    const s0 = t.s;
    update(t, H);
    assert.equal(t.v, 0, `${key}: still on the first frame after the key`);
    assert.equal(t.s, s0, `${key}: not a centimetre on (it braked ${key === 'fastDrive' ? '4 s and 55 m' : '2.8 s and 11.5 m'} before)`);
    run(t, 2);
    assert.equal(t.s, s0, 'and stays');
    press(t, ' ');
    update(t, H);
    assert.ok(Math.abs(t.v - v) < 0.01, `${key}: at speed on the first frame after resuming (${t.v}; it took ${key === 'fastDrive' ? '7.6' : '2.7'} s)`);
    assert.ok(Math.abs(t.s - (s0 + t.v * H)) < 1e-9, 'and moved that frame');
  }
  // The ride bar's play button and the minimap's are the same press.
  const t = riding('fastDrive');
  assert.equal(rideStatus(t).paused, false);
  press(t, ' ');
  update(t, H);
  assert.equal(rideStatus(t).paused, true);
  assert.equal(t.v, 0);
  // A speed change while moving still eases (only start and stop are immediate).
  press(t, ' ');
  update(t, H);
  press(t, '-');
  update(t, H);
  assert.ok(t.v > 20 && t.v < 27.78, `easing down to 30 km/h: ${t.v}`);
});

test('a looked-around street view no longer delays moving off: it moves at once and the look eases ahead', () => {
  const t = riding('slowDrive');
  press(t, ' ');
  update(t, H);
  t.look.yaw = 120;
  press(t, ' ');
  update(t, H);
  assert.ok(t.v > 8, `moving: ${t.v}`);
  run(t, 2);
  assert.ok(Math.abs(t.look.yaw) < 0.5, `faced ahead on the way: ${t.look.yaw}`);
});

// LA's speeds (no walking: 30, 100, 250 and 900 km/h).
const LA_SPEEDS = [
  { key: 'slowDrive', film: 'base', rate: 0.8333, default: true },
  { key: 'fastDrive', film: 'fastDrive', rate: 1 },
  { key: 'slowPlane', film: 'slowPlane', rate: 1 },
  { key: 'fastPlane', film: 'fastPlane', rate: 1 },
];

test('on the Scripps spur (s 806-940 and back) the speed controls work: walking pace is a rung between the tour\'s speeds', () => {
  const t = createTour(createTrack({ ...manifest(), speeds: LA_SPEEDS }));
  jumpTo(t, 700);
  t.paused = false;
  run(t, 30);
  assert.ok(t.s > 806 && t.s < 900, `on the spur: ${t.s}`);
  assert.ok(Math.abs(t.v - SPUR_MPS) < 0.05, `walking pace before any press: ${t.v}`);
  assert.equal(spurPaced(t), true);
  assert.equal(rideStatus(t).label, 'walking pace');
  // + : the speed asked on the road (Slow driving 30 km/h), then up the ladder, easing while moving.
  press(t, '+');
  assert.equal(rideStatus(t).label, 'Slow driving 30 km/h');
  run(t, 2);
  assert.ok(Math.abs(t.v - 8.333) < 0.05, `30 km/h on foot: ${t.v}`);
  press(t, '+');
  assert.equal(rideStatus(t).label, 'Fast driving 100 km/h');
  const sp = t.s;
  run(t, 1);
  assert.ok(t.v > 10 && t.s - sp > 9, `speeding up: ${t.v}, ${t.s - sp} m in 1 s`);
  // − − : back to 30, then walking pace (LA has no Walking 5 km/h); one more − would stand.
  press(t, '-');
  assert.equal(rideStatus(t).label, 'Slow driving 30 km/h');
  press(t, '-');
  assert.equal(rideStatus(t).label, 'walking pace');
  run(t, 5);
  assert.ok(Math.abs(t.v - SPUR_MPS) < 0.05 || t.dwell, `walking pace again (eased down): ${t.v}`);
  // Held at Scripps; ask 100 km/h while held: it moves off back to the road at it at once.
  for (let k = 0; k < 60 * 60 && !t.dwell; k += 1) update(t, H);
  assert.equal(t.dwell?.stop, 0, 'held at Scripps');
  press(t, '+');
  press(t, '+');
  assert.equal(t.dwell, null, 'a speed press leaves the hold');
  assert.equal(rideStatus(t).label, 'Fast driving 100 km/h');
  update(t, H);
  assert.ok(Math.abs(t.v - 27.778) < 0.05, `back to the road at 100 km/h from the first frame: ${t.v}`);
  for (let k = 0; k < 60 * 10 && t.s < 1080; k += 1) update(t, H);
  assert.ok(t.s > 1074, 'back on the road');
  assert.equal(t.spurFree, false, 'the next spur starts at walking pace again');
  // A tour that offers Walking 5 km/h: − from walking pace goes to it.
  const w = createTour(createTrack(manifest()));
  jumpTo(w, 700);
  w.rideIdx = ladderIdx(w.ladder, 'slowDrive', 1);
  w.paused = false;
  run(w, 30);
  assert.equal(rideStatus(w).label, 'walking pace');
  press(w, '-');
  assert.equal(rideStatus(w).label, 'Walking 5 km/h');
  run(w, 2);
  assert.ok(Math.abs(w.v - 1.389) < 0.05, `Walking 5 km/h on foot: ${w.v}`);
});

test('previous / next stop: along the route, music-player previous, the ends, the play state carried over', () => {
  const t = createTour(createTrack(manifest()));
  begin(t);
  // From the start, riding: next is Scripps (its hold, riding on after it).
  assert.equal(stopNavTarget(t, -1), null, 'at the start: no previous');
  assert.equal(stopNav(t, 1).stop.i, 0);
  assert.equal(t.dwell?.stop, 0);
  assert.equal(t.s, 940);
  assert.equal(t.paused, false, 'it was riding: it rides on after the hold');
  // At Scripps' hold: previous goes before it (the start), next to Route 66.
  assert.equal(stopNavTarget(t, -1).kind, 'start');
  assert.equal(stopNav(t, 1).stop.i, 1);
  assert.equal(stopNav(t, 1).stop.i, 2);
  assert.equal(stopNav(t, 1).kind, 'end', 'after the last stop: the end');
  assert.equal(t.s, 5000);
  assert.equal(t.paused, true);
  assert.equal(stopNavTarget(t, 1), null, 'at the end: no next');
  // From the end: previous is the last stop.
  assert.equal(stopNav(t, -1).stop.i, 2);
  // Paused stays paused.
  press(t, ' ');
  if (!t.paused) press(t, ' ');
  t.paused = true;
  assert.equal(stopNav(t, -1).stop.i, 1);
  assert.equal(t.paused, true, 'paused before: paused at the stop');
  // Between stops (past Route 66 by 400 m): previous goes back to Route 66 itself.
  jumpTo(t, 3400);
  assert.equal(stopNavTarget(t, -1).stop.i, 1);
  assert.equal(stopNavTarget(t, 1).stop.i, 2);
  // Just after leaving a stop's hold: previous goes to the one before it.
  jumpTo(t, 3000);
  assert.equal(t.dwell?.stop, 1);
  t.paused = false;
  t.holdDwell = false;
  for (let k = 0; k < 60 * 30 && t.dwell; k += 1) update(t, H);
  run(t, 0.5);
  assert.ok(t.s > 3000 && t.leftStop === 1);
  assert.equal(stopNavTarget(t, -1).stop.i, 0, `within ${PREV_GRACE_S} s of leaving Route 66: Scripps`);
  run(t, PREV_GRACE_S);
  assert.equal(stopNavTarget(t, -1).stop.i, 1, 'later: Route 66 again');
  // Before the first stop: previous goes to the start.
  jumpTo(t, 500);
  assert.equal(stopNavTarget(t, -1).kind, 'start');
  assert.equal(stopNav(t, -1).kind, 'start');
  assert.equal(t.s, 0);
});
