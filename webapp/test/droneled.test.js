import assert from 'node:assert/strict';
import test from 'node:test';

import { createTrack, routePoint, FAR_NEAR_M } from '../src/tour/track.js';
import { createTour, update, press, setMode, view, jumpTo, onFarStep, setRideMps, begin } from '../src/tour/controller.js';
import { creditLine, betweenInfo, nextStopHud, fmtCaptureDay } from '../src/tour/droneled.js';
import { MAX_FRAME_S } from '../src/tour/controller.js';

// A drone-led route: panos around two stops (s 0..20 and 1000..1020) and a far step between them
// (20 -> 1000, 980 m, no clip), its line bending east then north (the route's own geometry).
function manifest() {
  const S = [0, 10, 20, 1000, 1010, 1020];
  const panos = S.map((s, i) => ({ i, id: `p${i}`, s, lat: 39.3 + (s < 500 ? 0 : 0.008), lon: -76.6 + (s < 500 ? s * 1e-5 : 0.006), heading: 90, file: `panos/${i}.jpg` }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i],
    ...(s1 - S[i] > 60 ? { far: true, clip: null, rev: null } : { clip: `steps/${i}.mp4`, rev: `steps/${i}r.mp4` }) }));
  const stops = [{ i: 0, title: 'First', s: 10, pano: 1, narrationS: 2 }, { i: 1, title: 'Second', s: 1010, pano: 4, narrationS: 2 }];
  return { layout: 'drone-led', panos, steps, stops, clip: { frames: 81, fps: 16 } };
}
// The route's line: east 500 m, then north 480 m (a corner the straight pano-to-pano line would cut).
const ROUTE = [];
for (let s = 0; s <= 1020; s += 10) {
  const east = Math.min(s, 520);
  const north = Math.max(0, s - 520);
  ROUTE.push({ s, lat: 39.3 + north / 111320, lon: -76.6 + east / (111320 * Math.cos((39.3 * Math.PI) / 180)) });
}
const run = (t, seconds, h = 1 / 30) => {
  const ev = [];
  let maxJump = 0;
  for (let k = 0; k < seconds / h; k += 1) {
    const s0 = t.s;
    ev.push(...update(t, h));
    maxJump = Math.max(maxJump, Math.abs(t.s - s0));
  }
  return { ev, maxJump };
};

test('drone-led: the tour rides (Walk is not offered); far steps are marked; the route line gives position and heading', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  assert.equal(tr.droneLed, true);
  assert.equal(tr.isFar(1), false);
  assert.equal(tr.isFar(2), true);
  const t = createTour(tr, { mode: 'walk' });
  assert.equal(t.mode, 'ride');
  setMode(t, 'walk');
  assert.equal(t.mode, 'ride', 'M does nothing on a drone-led tour');
  // Mid far step: the route's corner, not the straight line between the panos.
  const p = tr.latLonAt(520);
  assert.ok(Math.abs(p.lat - 39.3) < 1e-6, 'at the corner, still on the east leg');
  assert.ok(tr.latLonAt(800).lat > 39.302, 'then north');
  assert.ok(Math.abs(tr.headingAt(300) - 90) < 1);
  assert.ok(Math.abs(tr.headingAt(800) - 0) < 1 || Math.abs(tr.headingAt(800) - 360) < 1);
  assert.equal(routePoint(null, 3), null);
  // An old (street) tour: unchanged.
  const old = createTrack({ ...manifest(), layout: undefined });
  assert.equal(old.droneLed, false);
  assert.equal(createTour(old).mode, 'walk');
});

test('drone-led: riding across a far step is continuous at the ride speed, with the between card and the panos near its ends', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  // From the first stop's pano, riding on at 15 m/s.
  jumpTo(t, 20);
  setRideMps(t, 15);
  press(t, 'ArrowUp');
  setRideMps(t, 15);
  const kinds = new Set();
  let nearAhead = false;
  let maxJump = 0;
  for (let k = 0; k < 90 * 30 && t.s < 995; k += 1) {
    const s0 = t.s;
    update(t, 1 / 30);
    maxJump = Math.max(maxJump, t.s - s0);
    const v = view(t);
    kinds.add(v.kind);
    if (v.kind === 'far' && v.near === 3) nearAhead = true;
    if (v.kind === 'far' && t.s > 60 && t.s < 960) assert.equal(v.near, null, `the between card at ${t.s.toFixed(1)}`);
  }
  assert.ok(t.s >= 995, `reached the far end (s ${t.s.toFixed(1)})`);
  assert.ok(kinds.has('far'));
  assert.ok(!kinds.has('clip') && !kinds.has('cut'), 'no clip, no per-pano hop across the far step');
  assert.ok(nearAhead, 'the pano ahead shows within 40 m of it');
  assert.ok(maxJump <= 15 / 30 + 1e-6, `continuous: at most one frame at 15 m/s (${maxJump.toFixed(3)} m)`);
  assert.equal(FAR_NEAR_M, 40);
});

test('drone-led: paused on a far step it halts where it is (no braking onto a pano a kilometre on); backwards works too', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  jumpTo(t, 20);
  press(t, 'ArrowUp');
  setRideMps(t, 10);
  run(t, 30);
  assert.ok(onFarStep(t), 'on the far step');
  const at = t.s;
  press(t, ' '); // pause
  const { ev } = run(t, 10);
  assert.equal(t.v, 0);
  assert.ok(t.s - at < 25, `halted within its braking distance (${(t.s - at).toFixed(1)} m), not at the pano 700 m on`);
  assert.ok(!ev.some((e) => e.type === 'arrive'), 'no arrival at a pano');
  assert.equal(view(t).kind, 'far');
  assert.equal(view(t).still, true);
  // Backwards from here: continuous toward the first stop.
  press(t, ' ');
  setRideMps(t, -6);
  const s1 = t.s;
  const r = run(t, 5);
  assert.ok(t.s < s1 - 20, 'riding back');
  assert.ok(r.maxJump <= 6 / 30 + 1e-6);
  assert.equal(view(t).dir, -1);
});

test('drone-led: a jump onto a far step lands there (paused); a jump near a pano lands on it', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  const ev = [];
  assert.equal(jumpTo(t, 500), null);
  ev.push(...update(t, 0));
  assert.equal(t.s, 500);
  assert.equal(t.paused, true);
  assert.equal(view(t).kind, 'far');
  assert.equal(view(t).near, null);
  assert.equal(jumpTo(t, 1003), 3, 'within 40 m of a pano: onto it');
  assert.equal(t.s, 1000);
  assert.equal(jumpTo(t, 1011), 4, 'a stop pano: its dwell begins');
  assert.equal(t.dwell?.stop, 1);
});

test('drone-led: riding into the far end stop eases in and holds there as today', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  jumpTo(t, 20);
  press(t, 'ArrowUp');
  setRideMps(t, 25);
  let arrived = null;
  for (let k = 0; k < 120 * 30 && !arrived; k += 1) {
    const e = update(t, 1 / 30).find((x) => x.type === 'stopArrive' && x.stop === 1);
    if (e) arrived = t.s;
  }
  assert.equal(arrived, 1010, 'arrived at the second stop');
  run(t, 2);
  assert.equal(t.s, 1010, 'and holds there through its dwell');
  assert.ok(t.dwell);
});

test('the street panel: the between-stops card says the next stop, its distance and time at the speed ridden', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const b = betweenInfo(tr, 400, 1, 10, 6);
  assert.equal(b.title, 'Second');
  assert.equal(b.distM, 610);
  assert.equal(b.line, 'Next stop: Second · 610 m · about 61 s at 10 m/s');
  assert.equal(betweenInfo(tr, 400, 1, 0, 15).timeText, 'about 41 s at 15 m/s', 'standing: the speed set');
  assert.equal(betweenInfo(tr, 400, -1, -6, 6).title, 'First', 'riding back: the stop behind');
  assert.equal(betweenInfo(tr, 1015, 1, 10, 6).title, 'The end of the route');
  assert.equal(betweenInfo(createTrack(manifest(), { route: ROUTE }), 100, 1, 2, 2).timeText, 'about 8 min at 2 m/s', '910 m at 2 m/s');
  assert.equal(nextStopHud(tr, 400, 1), 'next stop Second in 610 m');
  assert.equal(nextStopHud(tr, 30, -1), 'next stop First in 20 m');
});

test('the attribution line: Google, or a Mapillary photo\'s own (creator, date, CC BY-SA); none over the between card', () => {
  assert.equal(creditLine({ provider: 'streetview', date: '2026-08' }), '© Google · Street View 2026-08');
  assert.equal(creditLine({ date: '2026-08' }, { clip: true }), '© Google · Street View 2026-08 · in-between: generated');
  assert.equal(creditLine({ provider: 'mapillary', creator: 'jdoe', capturedAt: '2024-05-17T10:00:00Z', license: 'CC BY-SA 4.0' }), 'Mapillary · jdoe · 2024-05-17 · CC BY-SA 4.0');
  assert.equal(creditLine({ provider: 'panoramax', credit: 'jdoe', date: '2025-06-01', license: 'CC BY-SA 4.0' }), 'Panoramax · jdoe · 2025-06-01 · CC BY-SA 4.0');
  assert.equal(creditLine({ provider: 'mapillary', creator: 'jdoe', date: '2024-05' }), 'Mapillary · jdoe · 2024-05 · CC BY-SA');
  assert.equal(creditLine(null), '');
  // A Street View contributor's photosphere at a stop: its photographer, not Google.
  assert.equal(creditLine({ provider: 'streetview', contributor: true, credit: 'Cloudprint P. C.', date: '2022-01' }),
    '© Cloudprint P. C. · Street View 2022-01');
});

test('the panel switching along a far step: pano, then the card beyond 40 m, then the next pano within 40 m of it', () => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  // Standing at s (as a pause mid far step leaves it), facing dir.
  const at = (s, dir = 1) => {
    jumpTo(t, 20);
    t.s = s;
    t.lastDir = dir;
    const v = view(t);
    return v.kind === 'far' ? (v.near == null ? 'card' : `pano ${v.near}`) : v.kind;
  };
  assert.equal(at(20), 'pano', 'standing on the pano before the far step');
  assert.equal(at(45), 'pano 2', 'within 40 m of it (behind)');
  assert.equal(at(61), 'card');
  assert.equal(at(500), 'card');
  assert.equal(at(959), 'card');
  assert.equal(at(961), 'pano 3', 'within 40 m of the pano ahead');
});

test("Mapillary credit in worker2's manifest shape: credit, license, date in epoch ms (as a day)", () => {
  const p = { provider: 'mapillary', credit: 'Jane Rider', license: 'CC BY-SA 4.0', date: Date.UTC(2024, 4, 17, 14, 30) };
  assert.equal(creditLine(p), 'Mapillary · Jane Rider · 2024-05-17 · CC BY-SA 4.0');
  assert.equal(fmtCaptureDay(Date.UTC(2023, 0, 2)), '2023-01-02');
  assert.equal(fmtCaptureDay(String(Date.UTC(2023, 0, 2))), '2023-01-02', 'epoch ms as a string');
  assert.equal(fmtCaptureDay('2024-05-17T10:00:00Z'), '2024-05-17');
  assert.equal(fmtCaptureDay('2026-08'), '2026-08');
  assert.equal(fmtCaptureDay(null), '');
  assert.equal(creditLine({ provider: 'mapillary', credit: 'Jane Rider' }), 'Mapillary · Jane Rider · CC BY-SA', 'no date, no licence');
});

// A slow or throttled device: frames of 0.5 s (2 a second) and 1 s (1 a second) still cover the
// distance the set speed asks for; a longer gap catches up across a far step.
const ride = (fps, seconds, speed = 6, s0 = 100) => {
  const tr = createTrack(manifest(), { route: ROUTE });
  const t = createTour(tr);
  jumpTo(t, s0);
  press(t, 'ArrowUp');
  setRideMps(t, speed);
  for (let k = 0; k < 4 * 30; k += 1) update(t, 1 / 30); // up to speed
  const a = t.s;
  for (let k = 0; k < seconds * fps; k += 1) update(t, 1 / fps);
  return { t, d: t.s - a };
};

test('slow frames: at 2 and at 1 frame a second the ride across a far step covers its speed times the time', () => {
  assert.equal(MAX_FRAME_S, 1);
  for (const fps of [30, 2, 1]) {
    const { d } = ride(fps, 20);
    assert.ok(Math.abs(d - 6 * 20) < 0.5, `${fps} fps: ${d.toFixed(2)} m in 20 s at 6 m/s`);
  }
});

test('a longer gap on a far step catches up by jumping (short of its end), and nowhere else', () => {
  const { t } = ride(30, 1);
  const s = t.s;
  update(t, 31); // a page hidden for half a minute
  assert.ok(Math.abs(t.s - (s + 6 * 31)) < 1, `jumped on by the distance ridden (${(t.s - s).toFixed(1)} m)`);
  // Never past the far step's end less the margin: a gap of ten minutes stops short of the second stop.
  update(t, 600);
  assert.ok(t.s <= 1000 - 60 + 6 * 1 + 1e-6 && t.s > 900, `stopped short of the far end (${t.s.toFixed(1)})`);
  // Paused: nothing jumps.
  const tr = createTrack(manifest(), { route: ROUTE });
  const p = createTour(tr);
  jumpTo(p, 500);
  update(p, 60);
  assert.equal(p.s, 500);
});

test("slow frames: Walk's strides keep their pace at 2 frames a second (no clamp halving them)", () => {
  // A street track (Walk), holding forward for 10 s.
  const S = Array.from({ length: 40 }, (_, i) => i * 10);
  const panos = S.map((s, i) => ({ i, id: `q${i}`, s, lat: 39.3 + s * 1e-5, lon: -76.6, heading: 0, file: `p/${i}.jpg` }));
  const steps = S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: 10, clip: `c/${i}.mp4`, rev: `c/${i}r.mp4` }));
  const go = (fps) => {
    const t = createTour(createTrack({ panos, steps, stops: [], clip: { frames: 81, fps: 16 } }));
    press(t, 'ArrowUp');
    for (let k = 0; k < 10 * fps; k += 1) update(t, 1 / fps);
    return t.s;
  };
  const fast = go(30);
  const slow = go(2);
  assert.ok(fast > 5, `walked (${fast.toFixed(2)} m)`);
  assert.ok(Math.abs(slow - fast) < 0.15 * fast, `2 fps walks as far as 30 fps (${slow.toFixed(2)} vs ${fast.toFixed(2)} m)`);
  const slow1 = go(1);
  assert.ok(Math.abs(slow1 - fast) < 0.15 * fast, `1 fps walks as far as 30 fps (${slow1.toFixed(2)} vs ${fast.toFixed(2)} m)`);
});

test('Start plays a ride (it sat paused until space); a stop at the start begins with its dwell; Walk waits', () => {
  const t = createTour(createTrack(manifest(), { route: ROUTE }));
  assert.equal(t.mode, 'ride');
  assert.equal(t.paused, true, 'before Start');
  begin(t);
  assert.equal(t.paused, false, 'Start: riding');
  run(t, 2);
  assert.ok(t.s > 1, `moving: ${t.s}`);
  // A stop at the first pano: its dwell first.
  const m = manifest();
  m.stops[0] = { ...m.stops[0], s: 0, pano: 0 };
  const d = createTour(createTrack(m, { route: ROUTE }));
  begin(d);
  assert.equal(d.dwell?.stop, 0);
  // A walking tour (not drone-led) waits for its first stride.
  const w = createTour(createTrack({ ...manifest(), layout: undefined }, { route: ROUTE }));
  assert.equal(w.mode, 'walk');
  begin(w);
  assert.equal(w.paused, true);
});
