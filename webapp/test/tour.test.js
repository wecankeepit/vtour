import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack } from '../src/tour/track.js';
import {
  createTour, update, press, release, view, canLook, dragLook, setMode, rideSpeed, rideEntry, STOP_HOLD_S,
  STRIDE_HZ, STRIDE_PACE_X, WALK_PACES, walkPace, glideToPano, gaitMotion, atPano,
} from '../src/tour/controller.js';
import { createGait, stepGait, gaitOffsets } from '../src/tour/gait.js';
import { createDroneSync } from '../src/tour/sync.js';
import { projectPoint } from '../src/tour/project.js';

// Six panos 10 m apart heading east; step 2 has no clip; one stop at pano 3 (narration 2 s).
function manifest() {
  const panos = [0, 1, 2, 3, 4, 5].map((i) => ({ i, id: `p${i}`, s: i * 10, lat: 39, lon: -76 + i * 1e-4, heading: 90 }));
  const steps = [0, 1, 2, 3, 4].map((i) => ({ i, a: i, b: i + 1, s0: i * 10, s1: i * 10 + 10, gapM: 10,
    clip: i === 2 ? null : `steps/${i}.mp4`, rev: i === 2 ? null : `steps/${i}r.mp4` }));
  const stops = [{ i: 0, title: 'Stop', s: 31, pano: 3, heading: 180, pitch: 0, narrationS: 2 }];
  return { panos, steps, stops, clip: { frames: 81, fps: 16 } }; // clips 5 s long
}

function run(t, seconds, dt = 1 / 60) {
  const ev = [];
  for (let x = 0; x < seconds; x += dt) ev.push(...update(t, dt));
  return ev;
}

test('track: locate, nearest, next and stops', () => {
  const tr = createTrack(manifest());
  assert.deepEqual(tr.locate(15), { i: 1, f: 0.5 });
  assert.deepEqual(tr.locate(50), { i: 4, f: 1 });
  assert.equal(tr.nearestPano(14), 1);
  assert.equal(tr.nearestPano(16), 2);
  assert.equal(tr.nextPano(10, +1), 2);
  assert.equal(tr.nextPano(15, +1), 2);
  assert.equal(tr.nextPano(15, -1), 1);
  assert.equal(tr.stopAhead(5, +1).i, 0);
  assert.equal(tr.stops[0].panoS, 30);
});

const PANO = { stepMode: 'pano' };

test('walk, pano to pano: a keystroke takes one step; holding repeats; a stop halts it', () => {
  const t = createTour(createTrack(manifest()), PANO);
  press(t, 'ArrowUp');
  assert.ok(t.step, 'a step starts at once');
  assert.equal(view(t).kind, 'clip');
  release(t, 'ArrowUp');
  const ev = run(t, 4);
  assert.equal(t.k, 1, 'released: exactly one step');
  assert.ok(ev.some((e) => e.type === 'arrive' && e.pano === 1));
  assert.equal(view(t).kind, 'pano');
  press(t, 'ArrowUp'); // held: repeats through pano 2 and halts at the stop at pano 3
  const ev2 = run(t, 12);
  assert.equal(t.k, 3);
  assert.ok(ev2.some((e) => e.type === 'stopArrive' && e.stop === 0));
  assert.ok(t.dwell, 'standing at the stop');
  release(t, 'ArrowUp');
  run(t, 3); // the look turns to the stop's framing (90 -> 180)
  assert.ok(Math.abs(view(t).yaw - 180) < 0.5);
  press(t, 'ArrowDown');
  release(t, 'ArrowDown');
  const ev3 = run(t, 6);
  assert.ok(ev3.some((e) => e.type === 'stopLeave'));
  assert.equal(t.k, 2, 'one step back, after facing ahead again');
});

test('walk, pano to pano: a step without a clip is a cut; the ends of the route stop it', () => {
  const t = createTour(createTrack(manifest()), PANO);
  t.k = 2;
  t.s = 20;
  press(t, 'ArrowUp');
  assert.equal(view(t).kind, 'cut');
  const t2 = createTour(createTrack(manifest()), PANO);
  press(t2, 'ArrowDown');
  assert.equal(t2.step, null);
});

test('stopped: drag looks around only while standing; R faces ahead', () => {
  const t = createTour(createTrack(manifest()), PANO);
  assert.ok(canLook(t));
  dragLook(t, 45, 10);
  assert.equal(view(t).yaw, 135);
  press(t, 'ArrowUp');
  assert.equal(t.step, null, 'turns to face ahead first');
  assert.ok(!canLook(t));
  run(t, 0.5);
  assert.ok(t.step, 'then steps');
  press(t, 'r');
});

test('ride: constant speed, speed steps, easing into a stop, resuming after narration', () => {
  const t = createTour(createTrack(manifest()), { mode: 'ride' });
  assert.equal(t.paused, true);
  press(t, ' ');
  assert.equal(rideEntry(t).key, 'walk', 'a short tour without speeds starts walking');
  run(t, 2);
  assert.ok(t.v > 1 && t.s > 1.5, `moving: v ${t.v}, s ${t.s}`);
  press(t, '+');
  assert.equal(rideEntry(t).key, 'slowDrive');
  let ev = [];
  for (let k = 0; k < 20 * 30 && !ev.some((e) => e.type === 'stopArrive'); k += 1) ev = update(t, 1 / 30);
  assert.ok(ev.some((e) => e.type === 'stopArrive'), 'stops at the stop');
  assert.equal(t.s, 30);
  assert.equal(t.v, 0);
  ev = run(t, 2 + STOP_HOLD_S + 0.2);
  assert.ok(ev.some((e) => e.type === 'stopLeave'), 'moves on after the narration');
  run(t, 2); // turning back to the road, then off at walking pace
  assert.ok(t.s > 30);
});

test('ride: pause glides onto the next pano; backwards speeds ride back; end of route', () => {
  const t = createTour(createTrack(manifest()), { mode: 'ride' });
  press(t, ' ');
  run(t, 1.5);
  press(t, ' ');
  run(t, 8); // walking pace (the default on a short tour) onto the next pano
  assert.equal(t.v, 0);
  assert.ok(Number.isInteger(t.s / 10), `rests on a pano, s ${t.s}`);
  assert.ok(canLook(t));
  const s = t.s;
  press(t, 'ArrowDown');
  assert.ok(rideSpeed(t) < 0);
  run(t, 20);
  assert.ok(t.s < s);
  assert.equal(t.s, 0, 'stops at the start');
  assert.equal(t.paused, true);
});

test('mode switch mid-ride glides to a pano in walk', () => {
  const t = createTour(createTrack(manifest()), { mode: 'ride' });
  press(t, ' ');
  run(t, 2);
  setMode(t, 'walk');
  assert.ok(t.step);
  run(t, 4);
  assert.equal(t.step, null);
  assert.equal(t.s, t.track.panos[t.k].s);
});

// --- stride mode (the default) ------------------------------------------------------------------

const tap = (t, k, seconds = 1) => {
  press(t, k);
  release(t, k);
  return run(t, seconds);
};

test('stride: a keystroke is one stride of 0.75 m, back and forth; standing mid-step shows the clip frame', () => {
  const t = createTour(createTrack(manifest()));
  assert.equal(t.stepMode, 'stride');
  press(t, 'ArrowUp');
  release(t, 'ArrowUp');
  assert.ok(t.stride, 'a stride starts at once');
  run(t, 0.5 * (0.75 / (0.75 * STRIDE_HZ))); // half a stride at the default pace
  assert.ok(Math.abs(t.s - 0.375) < 0.03, `half way through the stride: s ${t.s}`);
  run(t, 1);
  assert.equal(t.stride, null);
  assert.ok(Math.abs(t.s - 0.75) < 1e-9, `one stride: s ${t.s}`);
  for (let j = 0; j < 3; j += 1) tap(t, 'ArrowUp');
  assert.ok(Math.abs(t.s - 3) < 1e-9, `four strides: s ${t.s}`);
  const v = view(t);
  assert.equal(v.kind, 'clip', 'standing between two panos: the clip frame');
  assert.equal(v.still, true);
  assert.equal(v.rate, 0, 'held, not playing');
  assert.ok(Math.abs(v.time - 0.3 * 5) < 1e-9, `the frame for s 3 (f 0.3): ${v.time}`);
  assert.ok(!canLook(t), 'between panos: no drag-look in place');
  tap(t, 'ArrowDown');
  assert.ok(Math.abs(t.s - 2.25) < 1e-9, `a stride back: s ${t.s}`);
  assert.equal(view(t).dir, -1, 'still on the reversed clip it walked back on');
  assert.ok(Math.abs(view(t).time - 0.775 * 5) < 1e-9, 'the reversed clip at 1 - f');
});

test('stride: the step length setting and the route ends', () => {
  const t = createTour(createTrack(manifest()), { strideM: 1.5 });
  tap(t, 'ArrowUp');
  assert.ok(Math.abs(t.s - 1.5) < 1e-9);
  const t2 = createTour(createTrack(manifest()), { strideM: 9 });
  assert.equal(t2.strideM, 1.5, 'clamped to 0.5..1.5 m');
  const t3 = createTour(createTrack(manifest()));
  const ev = tap(t3, 'ArrowDown');
  assert.equal(t3.s, 0);
  assert.ok(ev.some((e) => e.type === 'end'), 'the start of the route');
  t3.s = 49.6;
  tap(t3, 'ArrowUp');
  assert.equal(t3.s, 50, 'a short last stride onto the end');
});

test('stride: clip-slice timing: each press plays its own slice of the step clip, forward and reversed', () => {
  const t = createTour(createTrack(manifest()));
  t.s = 10; // pano 1: step 1's clip runs 0..5 s over s 10..20
  t.k = 1;
  press(t, 'ArrowUp');
  release(t, 'ArrowUp');
  const times = [];
  const rates = [];
  for (let x = 0; t.stride; x += 1) {
    update(t, 1 / 60);
    const v = view(t);
    if (!t.stride) break;
    assert.equal(v.kind, 'clip');
    assert.equal(v.i, 1);
    assert.equal(v.dir, 1);
    times.push(v.time);
    rates.push(v.rate);
  }
  assert.ok(times.every((x, j) => j === 0 || x > times[j - 1]), 'the slice plays forward');
  assert.ok(times[0] < 0.02 && times[times.length - 1] > 0.36 && times[times.length - 1] <= 0.375 + 1e-9,
    `0 .. 0.375 s of the clip (0.75 of 10 m): ${times[0]} .. ${times[times.length - 1]}`);
  // 0.75 m at 1.35 m/s over a 10 m step whose clip is 5 s: playing at 0.675x.
  assert.ok(rates.slice(1).every((r) => Math.abs(r - 0.675) < 1e-6), `rate ${rates.slice(0, 3)}`);
  assert.ok(Math.abs(view(t).time - 0.375) < 1e-9 && view(t).rate === 0, 'stands on the slice\'s last frame');
  // Back: the reversed clip, from 1 - 0.075 to 1 of it.
  press(t, 'ArrowDown');
  release(t, 'ArrowDown');
  update(t, 1 / 60);
  const v0 = view(t);
  assert.equal(v0.dir, -1);
  assert.ok(Math.abs(v0.time - (1 - 0.075) * 5) < 0.05, `reversed: ${v0.time}`);
  run(t, 1);
  assert.equal(t.s, 10);
  assert.equal(view(t).kind, 'pano', 'back on pano 1');
  // A stride across a step boundary moves from one clip into the next.
  t.s = 19.5;
  t.k = 1;
  press(t, 'ArrowUp');
  release(t, 'ArrowUp');
  const seen = new Set();
  while (t.stride) {
    update(t, 1 / 60);
    if (t.stride) seen.add(view(t).i);
  }
  assert.deepEqual([...seen].sort(), [1, 2]);
});

test('stride: a step without a clip cuts only when the stride crosses its midpoint', () => {
  const t = createTour(createTrack(manifest()));
  t.s = 20; // pano 2: step 2 (s 20..30) has no clip
  t.k = 2;
  const shown = () => { const v = view(t); return v.kind === 'pano' ? v.k : (v.f < 0.5 ? 2 : 3); }; // main.js: the nearer pano
  const panos = [];
  for (let j = 0; j < 13; j += 1) {
    press(t, 'ArrowUp');
    release(t, 'ArrowUp');
    while (t.stride) {
      update(t, 1 / 60);
      assert.notEqual(view(t).kind, 'clip');
      panos.push(shown());
    }
  }
  const cuts = panos.filter((k, j) => j > 0 && k !== panos[j - 1]).length;
  assert.equal(cuts, 1, 'one cut, from pano 2 to 3');
  assert.ok(Math.abs(t.s - 29.75) < 1e-9);
});

test('stride: holding walks on at the pace; letting go stops on a whole stride', () => {
  const t = createTour(createTrack(manifest()));
  press(t, 'ArrowUp');
  run(t, 1.5);
  assert.equal(t.stride.kind, 'hold');
  assert.ok(Math.abs(t.speed - 1.35) < 1e-6, `at the walking pace: ${t.speed}`);
  assert.equal(gaitMotion(t).kind, 'walk', 'the steady gait');
  release(t, 'ArrowUp');
  run(t, 2);
  assert.equal(t.stride, null);
  const n = t.s / 0.75;
  assert.ok(Math.abs(n - Math.round(n)) < 1e-9 && n >= 3, `whole strides: s ${t.s}`);
});

test('stride: the pace is stride x cadence (a walk), +/- up to a run; pano to pano keeps its own', () => {
  const t = createTour(createTrack(manifest()));
  assert.ok(Math.abs(walkPace(t) - 1.35) < 1e-9, `default: 0.75 m x 1.8/s: ${walkPace(t)}`);
  for (let j = 0; j < 9; j += 1) press(t, '+');
  assert.ok(Math.abs(walkPace(t) - 0.75 * STRIDE_HZ * STRIDE_PACE_X[STRIDE_PACE_X.length - 1]) < 1e-9);
  assert.ok(walkPace(t) > 3.9 && walkPace(t) < 4.2, `top: about 4 m/s, a run: ${walkPace(t)}`);
  for (let j = 0; j < 9; j += 1) press(t, '-');
  assert.ok(walkPace(t) < 1.35 && walkPace(t) > 0.9, `bottom: a stroll: ${walkPace(t)}`);
  const t2 = createTour(createTrack(manifest()), { strideM: 1 });
  assert.ok(Math.abs(walkPace(t2) - 1.8) < 1e-9, 'follows the stride length');
  const t3 = createTour(createTrack(manifest()), PANO);
  assert.equal(walkPace(t3), WALK_PACES[2], 'pano to pano: 7 m/s as before');
  press(t3, '+');
  assert.equal(walkPace(t3), WALK_PACES[3]);
  // A pressed stride takes stride / pace.
  const t4 = createTour(createTrack(manifest()));
  press(t4, '+');
  press(t4, 'ArrowUp');
  assert.ok(Math.abs(t4.stride.dur - 0.75 / walkPace(t4)) < 1e-9);
});

test('stride: holding, one bob per stride at every pace', () => {
  for (const idx of [0, 1, STRIDE_PACE_X.length - 1]) {
    const t = createTour(createTrack(manifest()));
    t.stridePaceIdx = idx;
    const g = createGait();
    press(t, 'ArrowUp');
    run(t, 1); // the first stride and into the hold
    const s0 = t.s;
    let bobs = 0;
    let prev = null;
    const dt = 1 / 240;
    for (let x = 0; x < 2.5 && t.s < 25; x += dt) {
      update(t, dt);
      const before = g.phase;
      stepGait(g, dt, gaitMotion(t));
      if (prev != null) {
        // a footfall each time the phase passes 0 or pi
        const a = before % Math.PI;
        const b = g.phase % Math.PI;
        if (b < a) bobs += 1;
      }
      prev = g.phase;
    }
    const strides = (t.s - s0) / 0.75;
    assert.ok(Math.abs(bobs - strides) <= 1.01, `pace ${walkPace(t).toFixed(2)} m/s: ${bobs} bobs over ${strides.toFixed(1)} strides`);
    release(t, 'ArrowUp');
  }
});

test('stride: walking into a stop halts there (pressed or held)', () => {
  const t = createTour(createTrack(manifest()));
  t.s = 29.5;
  t.k = 2;
  const ev = tap(t, 'ArrowUp');
  assert.equal(t.s, 30, 'a short stride onto the stop');
  assert.ok(ev.some((e) => e.type === 'stopArrive'));
  const t2 = createTour(createTrack(manifest()));
  t2.s = 21;
  t2.k = 2;
  press(t2, 'ArrowUp');
  const ev2 = run(t2, 8);
  assert.equal(t2.s, 30, 'held: brakes onto the stop');
  assert.ok(ev2.some((e) => e.type === 'stopArrive') && t2.dwell);
  // And walks off it again: the stop it stands on is not in the way (the tour starts on one).
  release(t2, 'ArrowUp');
  run(t2, 3); // the look turns to the stop's framing
  const ev3 = tap(t2, 'ArrowUp', 2);
  assert.ok(ev3.some((e) => e.type === 'stopLeave'));
  assert.ok(Math.abs(t2.s - 30.75) < 1e-9, `one stride on from the stop: s ${t2.s}`);
  press(t2, 'ArrowUp');
  run(t2, 2);
  assert.ok(t2.s > 32.5, `held: walks on past it: s ${t2.s}`);
});

test('stride: dragging between panos glides to the nearest one first, then looks around', () => {
  const t = createTour(createTrack(manifest()));
  t.s = 12.25;
  t.k = 1;
  assert.ok(!canLook(t));
  assert.ok(glideToPano(t), 'glides');
  assert.equal(gaitMotion(t), null, 'a glide: no bob');
  assert.equal(view(t).dir, -1, 'back to pano 1 (2.25 m), not on to pano 2 (7.75 m)');
  dragLook(t, 30, 0);
  assert.equal(t.look.yaw, 0, 'no look while gliding');
  run(t, 2);
  assert.equal(t.s, 10);
  assert.equal(atPano(t), 1);
  assert.ok(canLook(t));
  dragLook(t, 30, 0);
  assert.equal(view(t).yaw, 120);
  assert.equal(glideToPano(t), false, 'already at a pano');
  t.s = 17.5;
  t.look.yaw = 0;
  glideToPano(t);
  run(t, 2);
  assert.equal(t.s, 20, 'the nearer pano ahead');
});

test('stride: one bob and one arm swing per press, the arms alternating', () => {
  const t = createTour(createTrack(manifest()));
  const g = createGait();
  const strides = [];
  for (let j = 0; j < 2; j += 1) {
    press(t, 'ArrowUp');
    release(t, 'ArrowUp');
    const arms = [];
    const dys = [];
    while (t.stride) {
      update(t, 1 / 60);
      stepGait(g, 1 / 60, gaitMotion(t));
      const o = gaitOffsets(g, 1, 1);
      arms.push(o.arm);
      dys.push(o.dy);
    }
    run(t, 0.2);
    stepGait(g, 1 / 60, gaitMotion(t));
    const rest = gaitOffsets(g, 1, 1);
    assert.deepEqual([rest.dx, rest.dy, rest.arm], [0, 0, 0], 'still between presses');
    strides.push({ arms, dys });
  }
  for (const [j, { arms, dys }] of strides.entries()) {
    const side = j === 0 ? 1 : -1;
    const sa = arms.map((a) => a * side);
    assert.ok(sa.every((a) => a >= -1e-9), 'one arm, forward only');
    const peak = sa.indexOf(Math.max(...sa));
    assert.ok(sa.slice(0, peak).every((a, k) => k === 0 || a >= sa[k - 1] - 1e-9) && sa.slice(peak).every((a, k) => k === 0 || a <= sa[peak + k - 1] + 1e-9),
      'a single swing: up, then down');
    assert.ok(Math.max(...sa) > 15, `a full swing: ${Math.max(...sa)}`);
    const bob = dys.map((d) => -d);
    const bp = bob.indexOf(Math.max(...bob));
    assert.ok(bob.slice(0, bp).every((a, k) => k === 0 || a >= bob[k - 1] - 1e-9) && bob.slice(bp).every((a, k) => k === 0 || a <= bob[bp + k - 1] + 1e-9),
      'a single bob');
  }
});

test('gait: still when standing, periodic when walking', () => {
  const g = createGait();
  stepGait(g, 0.1, false);
  assert.deepEqual([gaitOffsets(g).dx, gaitOffsets(g).arm], [0, 0]);
  for (let j = 0; j < 60; j += 1) stepGait(g, 1 / 60, true);
  assert.ok(g.amp > 0.9);
  const o = gaitOffsets(g, 1, 1);
  assert.ok(Math.abs(o.dx) <= 5 && Math.abs(o.arm) <= 16);
  assert.ok(Math.abs(gaitOffsets(g, 0, 0).dx) < 1e-12, 'sway off');
  assert.equal(gaitOffsets(g, 0, 0).armVisible, 0, 'arm off');
  for (let j = 0; j < 120; j += 1) stepGait(g, 1 / 60, false); // two seconds standing
  assert.ok(g.amp < 0.01);
});

// Drone film: 30 still title frames at s 0, cruise to s 30 over 90 frames, a 60-frame dwell at stop 0,
// cruise to s 50 over 60 frames, 30 still end frames. 30 fps.
function droneTrack() {
  const rows = [];
  const add = (s, ph, stop = -1) => rows.push([rows.length / 30, s, 39, -76, 120, 90, -30, 0, ph, stop]);
  for (let j = 0; j < 30; j += 1) add(0, 0);
  for (let j = 1; j <= 90; j += 1) add((30 * j) / 90, 1);
  for (let j = 0; j < 60; j += 1) add(30, 3, 0);
  for (let j = 1; j <= 60; j += 1) add(30 + (20 * j) / 60, 1);
  for (let j = 0; j < 30; j += 1) add(50, 5);
  return { fps: 30, columns: ['t', 's', 'lat', 'lon', 'altEll', 'heading', 'pitch', 'roll', 'phase', 'stop'],
    phases: ['title', 'cruise', 'approach', 'dwell', 'depart', 'end', 'gap'], rows };
}

test('drone sync: same place at every stop, by distance between, dwell clock at stops', () => {
  const sync = createDroneSync(droneTrack(), [{ i: 0, s: 30 }], 0, 50);
  const t0 = sync.droneTime(0);
  assert.ok(Math.abs(t0 - 29 / 30) < 1e-9, `starts where the film moves off: ${t0}`);
  assert.ok(Math.abs(sync.droneTime(30) - 120 / 30) < 1e-9, 'arrives with the dwell');
  assert.ok(Math.abs(sync.droneTime(15) - (30 + 44) / 30) < 0.05, 'the frame that has reached s 15');
  assert.ok(Math.abs(sync.droneTime(30, 0, 1) - (120 + 30) / 30) < 1e-9, 'one second into the dwell');
  assert.ok(Math.abs(sync.droneTime(30, 0, 99) - 179 / 30) < 1e-9, 'holds the last dwell frame');
  assert.ok(Math.abs(sync.droneTime(40) - (179 + 30) / 30) < 0.05, 'after the stop, by distance');
  assert.ok(Math.abs(sync.droneTime(50) - 239 / 30) < 1e-9, 'end: where the film stops moving');
  let prev = -1;
  for (let s = 0; s <= 50; s += 0.5) {
    const t = sync.droneTime(s);
    assert.ok(t >= prev - 1e-9, `monotone at s ${s}`);
    prev = t;
  }
  assert.equal(sync.droneTime(-5), t0, 'clamped before the start');
});

test('drone sync: player stops at different s than the film still meet at the dwell', () => {
  const sync = createDroneSync(droneTrack(), [{ i: 0, s: 26 }], 0, 50);
  assert.ok(Math.abs(sync.droneTime(26) - 120 / 30) < 1e-9, 'the stop is the dwell start');
  assert.ok(Math.abs(sync.droneTime(13) - (30 + 38) / 30) < 0.05, 'between: by place');
});

test('drone sync: on the view-centre column when the track has it', () => {
  const tr = droneTrack();
  tr.columns = [...tr.columns, 'sView'];
  // The camera looks 10 m ahead of its own s while cruising (5 ahead of the dwell's own s).
  tr.rows = tr.rows.map((r) => [...r, r[8] === 1 ? Math.min(50, r[1] + 10) : r[1]]);
  const sync = createDroneSync(tr, [{ i: 0, s: 30 }], 0, 50);
  const t = sync.droneTime(20);
  const row = tr.rows[Math.round(t * 30)];
  assert.ok(Math.abs(row[10] - 20) < 0.5 && Math.abs(row[1] - 10) < 0.5, `the frame looking at s 20 (camera at ${row[1]})`);
});

test('projection: straight ahead at the pitch is the centre; left and right', () => {
  const pose = { lat: 39, lon: -76, alt: 120, heading: 0, pitch: -45, roll: 0 };
  const dLat = 120 / 111195; // 120 m north at ground level: 45 deg down ahead
  const c = projectPoint(pose, 39 + dLat, -76, 0, 60, 16 / 9);
  assert.ok(Math.abs(c.x - 0.5) < 1e-6 && Math.abs(c.y - 0.5) < 1e-3, JSON.stringify(c));
  const east = projectPoint(pose, 39 + dLat, -76 + 20 / (111195 * Math.cos((39 * Math.PI) / 180)), 0, 60, 16 / 9);
  assert.ok(east.x > 0.5, 'east of the centre line is to the right when heading north');
  assert.equal(projectPoint(pose, 39 - dLat, -76, 0, 60, 16 / 9), null, 'behind');
});

test('drone film: followed by playbackRate, not seeks (a seek is a range request on the shared connection)', async () => {
  const { followRate, inBuffered, RATE_CLOSE_S } = await import('../src/view/drone.js');
  assert.equal(followRate(1.6, 0), 1.6, 'Shift-run: the place\'s own rate');
  assert.equal(followRate(1, RATE_CLOSE_S), 2, 'behind by RATE_CLOSE_S: one more second a second');
  assert.equal(followRate(1, -10), 0.0625, 'ahead: as slow as it goes');
  assert.equal(followRate(40, 0), 16, 'never past 16x');
  const buf = { length: 2, start: (i) => [0, 50][i], end: (i) => [20, 60][i] };
  assert.equal(inBuffered(buf, 10), true);
  assert.equal(inBuffered(buf, 30), false);
  assert.equal(inBuffered(buf, 55), true);
  assert.equal(inBuffered({ length: 0 }, 1), false);
});

test('drone sync: a view-centre column held in 5 m steps still maps to a film time that moves on smoothly', async () => {
  const { createDroneSync } = await import('../src/tour/sync.js');
  // 60 s at 30 fps; the camera moves 3 m a second, its view-centre s held in 5 m steps (the chase films).
  const rows = [];
  for (let j = 0; j < 1800; j += 1) {
    const t = j / 30;
    const s = 10 + t * 3;
    rows.push([t, s, 0, 0, 0, 0, 0, 0, 0, -1, Math.floor(s / 5) * 5]);
  }
  const track = { fps: 30, columns: ['t', 's', 'lat', 'lon', 'altEll', 'heading', 'pitch', 'roll', 'phase', 'stop', 'sView'], rows, phases: ['move', 'dwell'] };
  const sync = createDroneSync(track, [], 0, 200);
  const ts = [];
  for (let s = 40; s <= 60; s += 0.25) ts.push(sync.droneTime(s));
  const steps = ts.slice(1).map((t, k) => t - ts[k]);
  assert.ok(steps.every((d) => d > 0), 'never stands still while the player walks on');
  assert.ok(Math.max(...steps) < 0.2, `no jumps: largest ${Math.max(...steps).toFixed(3)} s for 0.25 m`);
  // At a step point it is the frame that first reached it, as before.
  assert.ok(Math.abs(sync.droneTime(50) - rows.findIndex((r) => r[10] >= 50) / 30) < 1e-9);
});

test('a stop held for its video card: Ride waits for the person; an early or held press does not dismiss it', async () => {
  const C = await import('../src/tour/controller.js');
  const t = C.createTour(createTrack(manifest()));
  C.press(t, 'm'); // Ride
  C.press(t, ' ');
  let arrived = false;
  for (let k = 0; k < 1200 && !arrived; k += 1) arrived = C.update(t, 1 / 30).some((e) => e.type === 'stopArrive');
  assert.ok(arrived && t.dwell, 'rode into the stop');
  t.holdDwell = true; // the app: a default video's card is open
  run(t, 10);
  assert.ok(t.dwell, 'held well past the narration (2 s) and STOP_HOLD_S');
  // Space at once (within HOLD_GRACE_S of a fresh arrival) is ignored; later it means go on.
  t.dwell.t = 0.2;
  C.press(t, ' ');
  assert.equal(t.holdDwell, true, 'a press meant before the card was seen');
  run(t, 1);
  C.press(t, ' ');
  assert.equal(t.holdDwell, false);
  assert.equal(t.paused, false, 'Space at a held stop goes on, it does not pause');
  run(t, 2);
  assert.equal(t.dwell, null, 'and the ride moves on');
});

test('a stop held for its video card in Walk: a fresh forward press after the grace walks on', async () => {
  const C = await import('../src/tour/controller.js');
  const t = C.createTour(createTrack(manifest()), { stepMode: 'pano' });
  for (let k = 0; k < 3; k += 1) tap(t, 'ArrowUp', 3.5);
  assert.ok(t.dwell, 'walked into the stop');
  t.holdDwell = true;
  t.dwell.t = 0.1;
  C.press(t, 'ArrowUp');
  C.release(t, 'ArrowUp');
  assert.ok(t.dwell, 'too soon: ignored');
  run(t, 1);
  C.press(t, 'ArrowUp');
  C.release(t, 'ArrowUp');
  assert.equal(t.dwell, null, 'walks on');
  assert.equal(t.holdDwell, false);
});
