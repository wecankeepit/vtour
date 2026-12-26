import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import {
  createTour, update, canLook, rideSpeed, setRideMps, DEFAULT_FOV, press, release, walkPace, movePace, running, jumpTo, view,
  gaitMotion,
} from '../src/tour/controller.js';
import { nearestOnRoute } from '../src/view/minimap.js';
import { createGestures, GESTURE } from '../src/input/gestures.js';
import {
  streetGesture, backButton, rideAction, rideStatus, toggleMode, nextLayout, lookedAway, pumpTaps, LAYOUTS,
} from '../src/input/controls.js';

// Six panos 10 m apart heading east; step 2 has no clip; one stop at pano 3 (as test/tour.test.js).
function manifest() {
  const panos = [0, 1, 2, 3, 4, 5].map((i) => ({ i, id: `p${i}`, s: i * 10, lat: 39, lon: -76 + i * 1e-4, heading: 90 }));
  const steps = [0, 1, 2, 3, 4].map((i) => ({ i, a: i, b: i + 1, s0: i * 10, s1: i * 10 + 10, gapM: 10,
    clip: i === 2 ? null : `steps/${i}.mp4`, rev: i === 2 ? null : `steps/${i}r.mp4` }));
  const stops = [{ i: 0, title: 'Stop', s: 31, pano: 3, heading: 180, pitch: 0, narrationS: 2 }];
  return { panos, steps, stops, clip: { frames: 81, fps: 16 } };
}
const run = (t, seconds, dt = 1 / 60) => { for (let x = 0; x < seconds; x += dt) update(t, dt); };
const types = (evs) => evs.map((e) => e.type);
const LOOK = { w: 800, h: 460 };

// --- the classifier ----------------------------------------------------------------------------------

test('gestures: a quick press is a tap; a still press past holdMs is a hold until it lifts', () => {
  const g = createGestures();
  assert.deepEqual(g.down(1, 100, 100, 0), []);
  assert.deepEqual(types(g.tick(100)), []);
  assert.deepEqual(g.up(1, 103, 102, 150), [{ type: 'tap', x: 103, y: 102 }], 'moved 3.6 px: still a tap');
  g.down(2, 100, 100, 1000);
  assert.deepEqual(types(g.tick(1000 + GESTURE.holdMs - 1)), []);
  assert.deepEqual(types(g.tick(1000 + GESTURE.holdMs)), ['holdstart']);
  assert.deepEqual(types(g.move(2, 120, 100)), [], 'moving while holding does not look around');
  assert.deepEqual(types(g.up(2, 120, 100, 2500)), ['holdend']);
  assert.equal(g.mode, null);
});

test('gestures: a move past the slop is a drag, with its moves as deltas; under it, still a tap', () => {
  const g = createGestures();
  g.down(1, 100, 100, 0);
  assert.deepEqual(g.move(1, 108, 100), [], '8 px: not yet');
  const ev = g.move(1, 112, 100);
  assert.deepEqual(types(ev), ['dragstart', 'drag']);
  assert.deepEqual(ev[1], { type: 'drag', dx: 12, dy: 0 }, 'the first drag carries the whole move so far');
  assert.deepEqual(g.move(1, 130, 90), [{ type: 'drag', dx: 18, dy: -10 }]);
  assert.deepEqual(types(g.tick(5000)), [], 'a drag never turns into a hold');
  assert.deepEqual(types(g.up(1, 130, 90, 5000)), ['dragend']);
});

test('gestures: two fingers pinch (scale = distance ratio), and lifting them makes no tap', () => {
  const g = createGestures();
  g.down(1, 100, 100, 0);
  assert.deepEqual(types(g.down(2, 200, 100, 20)), ['pinchstart']);
  assert.deepEqual(g.move(2, 300, 100), [{ type: 'pinch', scale: 2 }]);
  assert.deepEqual(g.move(1, 200, 100), [{ type: 'pinch', scale: 0.5 }]);
  assert.deepEqual(types(g.up(1, 200, 100, 400)), ['pinchend']);
  assert.deepEqual(g.move(2, 330, 100), [], 'the last finger does nothing');
  assert.deepEqual(g.up(2, 330, 100, 450), []);
  assert.deepEqual(types(g.tick(2000)), []);
  // A pinch that starts mid-drag ends the drag first.
  g.down(1, 0, 0, 3000);
  g.move(1, 50, 0);
  assert.deepEqual(types(g.down(2, 100, 0, 3100)), ['dragend', 'pinchstart']);
});

test('gestures: a double tap only when the first tap asked to wait; else two taps at once', () => {
  const g = createGestures();
  g.down(1, 100, 100, 0);
  assert.deepEqual(types(g.up(1, 100, 100, 80)), ['tap'], 'no wait: reported at once');
  g.down(2, 102, 101, 200);
  assert.deepEqual(types(g.up(2, 102, 101, 260)), ['tap']);
  // Waiting: the first tap is held back; a second near and soon makes a double tap and no taps.
  g.down(3, 100, 100, 1000, { waitDouble: true });
  assert.deepEqual(g.up(3, 100, 100, 1060), []);
  assert.ok(g.pending);
  g.down(4, 110, 105, 1200);
  assert.deepEqual(types(g.up(4, 110, 105, 1250)), ['doubletap']);
  assert.deepEqual(types(g.tick(2000)), []);
  // Waiting, and no second: the tap comes after doubleMs.
  g.down(5, 100, 100, 3000, { waitDouble: true });
  g.up(5, 100, 100, 3050);
  assert.deepEqual(types(g.tick(3050 + GESTURE.doubleMs - 10)), []);
  assert.deepEqual(types(g.tick(3050 + GESTURE.doubleMs + 1)), ['tap']);
  // Waiting, and the second press becomes a hold: the first tap is reported before the hold.
  g.down(6, 100, 100, 5000, { waitDouble: true });
  g.up(6, 100, 100, 5040);
  g.down(7, 100, 100, 5100);
  assert.deepEqual(types(g.tick(5100 + GESTURE.holdMs)), ['tap', 'holdstart']);
  // Too far apart for a double tap: two taps.
  g.up(7, 100, 100, 6000);
  g.down(8, 100, 100, 7000, { waitDouble: true });
  g.up(8, 100, 100, 7040);
  g.down(9, 300, 100, 7100);
  assert.deepEqual(types(g.up(9, 300, 100, 7150)), ['tap', 'tap']);
});

test('gestures: a lift that comes late after the tick started a hold is still a tap (marked late)', () => {
  const g = createGestures();
  g.down(1, 0, 0, 1000);
  assert.deepEqual(types(g.tick(1000 + GESTURE.holdMs + 50)), ['holdstart'], 'the page was busy: the tick ran first');
  assert.deepEqual(g.up(1, 0, 0, 1080), [{ type: 'holdend' }, { type: 'tap', x: 0, y: 0, late: true }], 'the lift itself was at 80 ms');
  // Walk: the hold already took the stride; Ride: the hold's end paused it, once.
  const t = createTour(createTrack(manifest()));
  streetGesture(t, { type: 'holdstart' }, LOOK);
  streetGesture(t, { type: 'holdend' }, LOOK);
  streetGesture(t, { type: 'tap', late: true }, LOOK);
  run(t, 1.5);
  assert.ok(Math.abs(t.s - 0.75) < 1e-6, `one stride, not two: ${t.s}`);
  toggleMode(t);
  rideAction(t, 'pause');
  assert.equal(t.paused, false);
  streetGesture(t, { type: 'holdstart' }, LOOK);
  streetGesture(t, { type: 'holdend' }, LOOK);
  streetGesture(t, { type: 'tap', late: true }, LOOK);
  assert.equal(t.paused, true, 'a still press of any length in Ride pauses');
});

test('gestures: a cancelled pointer ends its hold or drag and never taps; a second finger during a hold is run', () => {
  const g = createGestures();
  g.down(1, 0, 0, 0);
  assert.deepEqual(g.cancel(1), []);
  assert.deepEqual(types(g.tick(1000)), [], 'no hold, no tap');
  g.down(2, 0, 0, 2000);
  g.tick(2000 + GESTURE.holdMs);
  assert.deepEqual(types(g.down(3, 50, 50, 2500)), ['runstart'], 'no pinch while holding: run');
  assert.deepEqual(types(g.down(4, 60, 60, 2550)), [], 'a third finger: nothing');
  assert.deepEqual(types(g.up(3, 50, 50, 2600)), ['runend'], 'the second finger lifting ends the run, not the hold');
  assert.equal(g.mode, 'hold');
  g.up(4, 60, 60, 2650);
  assert.deepEqual(types(g.down(5, 50, 50, 2700)), ['runstart'], 'and again');
  assert.deepEqual(types(g.cancel(2)), ['runend', 'holdend'], 'the hold ending ends the run');
  assert.deepEqual(types(g.up(5, 50, 50, 2800)), [], 'its finger lifting later: nothing more');
  assert.equal(g.mode, null);
  // The holding finger lifting first.
  g.down(6, 0, 0, 5000);
  g.tick(5000 + GESTURE.holdMs);
  g.down(7, 40, 0, 5400);
  assert.deepEqual(types(g.up(6, 0, 0, 5600)), ['runend', 'holdend']);
  assert.deepEqual(types(g.up(7, 40, 0, 5700)), []);
});

// --- the controls -----------------------------------------------------------------------------------

test('controls: a tap on the street is one stride; a hold walks on and stops on a whole stride', () => {
  const t = createTour(createTrack(manifest()));
  streetGesture(t, { type: 'tap' }, LOOK);
  run(t, 1.5);
  assert.ok(Math.abs(t.s - 0.75) < 1e-6, `one stride: ${t.s}`);
  for (let j = 0; j < 2; j += 1) {
    streetGesture(t, { type: 'tap' }, LOOK);
    run(t, 1.5);
  }
  assert.ok(Math.abs(t.s - 2.25) < 1e-6, `three strides: ${t.s}`);
  streetGesture(t, { type: 'holdstart' }, LOOK);
  run(t, 3);
  assert.ok(t.s > 5, `walking on: ${t.s}`);
  streetGesture(t, { type: 'holdend' }, LOOK);
  run(t, 3);
  assert.equal(t.stride, null);
  const strides = t.s / 0.75;
  assert.ok(Math.abs(strides - Math.round(strides)) < 1e-6, `whole strides: ${strides}`);
});

test('controls: a tap during a stride is kept and walks on when it ends (one at most)', () => {
  const t = createTour(createTrack(manifest()));
  const go = (s) => { for (let x = 0; x < s; x += 1 / 60) { update(t, 1 / 60); pumpTaps(t); } };
  streetGesture(t, { type: 'tap' }, LOOK);
  go(0.2);
  assert.ok(t.stride, 'mid-stride');
  streetGesture(t, { type: 'tap' }, LOOK);
  streetGesture(t, { type: 'tap' }, LOOK);
  go(3);
  assert.ok(Math.abs(t.s - 1.5) < 1e-6, `two strides: the kept tap, not three: ${t.s}`);
  assert.ok(!t.queuedTap);
  // Switching to Ride drops a kept tap.
  streetGesture(t, { type: 'tap' }, LOOK);
  streetGesture(t, { type: 'tap' }, LOOK);
  toggleMode(t);
  assert.equal(pumpTaps(t), false);
  assert.ok(!t.queuedTap);
});

test('controls: the back button taps a stride back and holds to walk back', () => {
  const t = createTour(createTrack(manifest()));
  t.s = 20;
  t.k = 2;
  backButton(t, true);
  backButton(t, false);
  run(t, 1.5);
  assert.ok(Math.abs(t.s - 19.25) < 1e-6, `one stride back: ${t.s}`);
  backButton(t, true);
  run(t, 3);
  assert.ok(t.s < 16, `walking back: ${t.s}`);
  backButton(t, false);
  run(t, 3);
  assert.equal(t.stride, null);
});

test('controls: drag looks around, pinch zooms, double tap faces ahead; mid-step a drag glides to a pano first', () => {
  const t = createTour(createTrack(manifest()));
  assert.ok(canLook(t));
  assert.equal(lookedAway(t), false);
  streetGesture(t, { type: 'dragstart' }, LOOK);
  streetGesture(t, { type: 'drag', dx: -100, dy: 0 }, LOOK);
  assert.ok(Math.abs(t.look.yaw - 10) < 1e-6, `100 px of an 80 deg, 800 px view: 10 deg: ${t.look.yaw}`);
  streetGesture(t, { type: 'pinch', scale: 2 }, LOOK);
  assert.ok(Math.abs(t.look.fov - DEFAULT_FOV / 2) < 1e-6, 'fingers apart: zoom in');
  assert.equal(lookedAway(t), true);
  streetGesture(t, { type: 'doubletap' }, LOOK);
  run(t, 2);
  assert.equal(lookedAway(t), false, 'faced ahead');
  // Mid-step: not lookable; the drag start glides to the nearer pano, then drags look.
  streetGesture(t, { type: 'tap' }, LOOK);
  run(t, 1.5);
  assert.ok(!canLook(t));
  streetGesture(t, { type: 'dragstart' }, LOOK);
  assert.ok(t.step?.glide, 'gliding');
  assert.equal(streetGesture(t, { type: 'drag', dx: 50, dy: 0 }, LOOK), false, 'no look until it arrives');
  run(t, 1);
  assert.ok(canLook(t));
});

test('controls: Ride bar slower, pause and faster; a tap pauses and resumes; the readout', () => {
  const t = createTour(createTrack(manifest()));
  toggleMode(t);
  assert.equal(t.mode, 'ride');
  rideAction(t, 'pause'); // go
  const i0 = t.rideIdx;
  assert.equal(rideStatus(t).paused, false);
  rideAction(t, 'faster');
  assert.equal(t.rideIdx, i0 + 1);
  assert.equal(rideStatus(t).label, 'Slow driving 30 km/h');
  rideAction(t, 'slower');
  rideAction(t, 'slower');
  assert.equal(t.rideIdx, i0 - 1);
  streetGesture(t, { type: 'tap' }, LOOK);
  assert.equal(t.paused, true);
  assert.deepEqual(rideStatus(t), { paused: true, label: 'paused' });
  streetGesture(t, { type: 'tap' }, LOOK);
  assert.equal(t.paused, false);
  for (let j = 0; j < 20; j += 1) rideAction(t, 'faster');
  assert.equal(rideStatus(t).label, 'Fast driving 100 km/h', 'capped at the fastest offered');
  for (let j = 0; j < 20; j += 1) rideAction(t, 'slower');
  assert.equal(rideStatus(t).label, 'Slow driving back 30 km/h', 'backwards: slow driving at most');
  assert.ok(rideSpeed(t) < 0);
  toggleMode(t);
  assert.equal(t.mode, 'walk');
});

test('controls: the layout button cycles side by side, picture in picture, off', () => {
  assert.deepEqual(LAYOUTS.map(nextLayout), ['pip', 'off', 'sbs']);
});

// --- run and the minimap jump ---------------------------------------------------------------------

test('controls: a second finger during a hold runs (3x the pace) while it stays down, easing back after', () => {
  const t = createTour(createTrack(manifest()));
  streetGesture(t, { type: 'holdstart' }, LOOK);
  run(t, 1);
  const walk = t.speed;
  assert.ok(Math.abs(walk - 1.35) < 0.05, `walking at the pace: ${walk}`);
  streetGesture(t, { type: 'runstart' }, LOOK);
  assert.ok(running(t));
  run(t, 0.8);
  assert.ok(Math.abs(t.speed - 3 * 1.35) < 0.1, `running at 3x: ${t.speed}`);
  streetGesture(t, { type: 'runend' }, LOOK);
  assert.equal(running(t), false);
  update(t, 1 / 60);
  assert.ok(t.speed > 3, 'eases back, not a jump');
  run(t, 0.8);
  assert.ok(Math.abs(t.speed - 1.35) < 0.05, `back to the walk: ${t.speed}`);
  streetGesture(t, { type: 'holdend' }, LOOK);
});

test('run: Shift with the arrow is 3x the current pace; + / - still change the pace; gait follows', () => {
  const t = createTour(createTrack({ ...manifest(), stops: [] }));
  press(t, '+');
  assert.ok(Math.abs(walkPace(t) - 2.025) < 1e-9);
  press(t, 'Shift');
  press(t, 'ArrowUp');
  assert.equal(movePace(t), 3 * walkPace(t));
  run(t, 1.5);
  assert.ok(Math.abs(t.speed - 3 * 2.025) < 0.1, `run at 3x the raised pace: ${t.speed}`);
  assert.ok(Math.abs(gaitMotion(t).cycleHz - (3 * 2.025) / (2 * 0.75)) < 0.1, 'the cadence follows');
  release(t, 'Shift');
  run(t, 1);
  assert.ok(Math.abs(t.speed - 2.025) < 0.05, `eases back to the walk: ${t.speed}`);
  release(t, 'ArrowUp');
  // A single pressed stride with Shift: one stride, a third of the time.
  run(t, 3);
  const s0 = t.s;
  press(t, 'Shift');
  press(t, 'ArrowUp');
  release(t, 'ArrowUp');
  const dur = t.stride.dur;
  assert.ok(Math.abs(dur - 0.75 / (3 * 2.025)) < 1e-9, `${dur}`);
  run(t, 1);
  assert.ok(Math.abs(t.s - s0 - 0.75) < 1e-6);
  release(t, 'Shift');
  // Ride ignores it.
  toggleMode(t);
  press(t, 'Shift');
  assert.equal(running(t), false);
});

test('jump: to the nearest pano, stopped, facing ahead; a stop begins its dwell, elsewhere no narration', () => {
  const t = createTour(createTrack(manifest()));
  press(t, 'ArrowUp');
  run(t, 0.3);
  t.look.yaw = 40;
  let ev = jumpTo(t, 22);
  assert.equal(ev, 2);
  assert.equal(t.s, 20);
  assert.equal(t.stride, null);
  assert.equal(t.look.yaw, 0);
  let evs = types(update(t, 1 / 60));
  assert.ok(evs.includes('jump') && !evs.includes('stopArrive'), evs.join());
  assert.equal(view(t).kind, 'pano');
  assert.ok(canLook(t), 'standing: look around');
  ev = jumpTo(t, 33);
  assert.equal(ev, 3);
  evs = types(update(t, 1 / 60));
  assert.ok(evs.includes('stopArrive'), 'the stop pano: its dwell and narration');
  ev = jumpTo(t, 4);
  evs = types(update(t, 1 / 60));
  assert.ok(evs.includes('stopLeave') && !evs.includes('stopArrive'), `leaving the stop: ${evs.join()}`);
  // Ride: paused at the pano.
  toggleMode(t);
  press(t, ' ');
  run(t, 2);
  assert.ok(t.v > 0);
  jumpTo(t, 47);
  assert.equal(t.s, 50);
  assert.equal(t.v, 0);
  assert.equal(t.paused, true);
  run(t, 1);
  assert.equal(t.s, 50, 'stays there');
  jumpTo(t, -100);
  assert.equal(t.s, 0, 'clamped to the route');
});

test('minimap: the route point nearest a click, interpolated along the segment', () => {
  const route = [{ s: 0, p: [0, 0] }, { s: 100, p: [100, 0] }, { s: 200, p: [100, 100] }];
  assert.deepEqual(nearestOnRoute(route, 30, 5), { s: 30, d: 5 });
  assert.deepEqual(nearestOnRoute(route, 104, 50), { s: 150, d: 4 });
  assert.equal(nearestOnRoute(route, -10, 0).s, 0);
  assert.equal(nearestOnRoute(route, 100, 130).s, 200);
});
