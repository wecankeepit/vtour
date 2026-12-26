import assert from 'node:assert/strict';
import test from 'node:test';

import { insetIndex, nearestInset, insetYaw, insetWants, createInsetPicker, INSET_MAX_M, INSET_SWITCH_MS } from '../src/tour/inset.js';
import { createTrack } from '../src/tour/track.js';
import { nextStopLine } from '../src/tour/droneled.js';

// worker2's inset.json shape (2026-11-21): one panorama about every 20 m, a gap of 300 m (no Street View
// or Mapillary), and a foot spur out and back over [1000, 1100] (its panoramas also at sBack).
const P = [];
for (let s = 0; s <= 600; s += 20) P.push({ id: `a${s}`, s, heading: 90, centerHeading: 80, file: `inset/${s}.jpg`, lo: `inset-lo/${s}.jpg`, provider: 'streetview', date: '2024-05' });
for (let s = 900; s <= 1000; s += 20) P.push({ id: `b${s}`, s, heading: 90, centerHeading: 80, file: `inset/${s}.jpg`, lo: `inset-lo/${s}.jpg`, provider: 'mapillary', credit: 'someone', license: 'CC BY-SA 4.0', date: 1700000000000 });
P.push({ id: 'spur1', s: 1030, sBack: 1070, heading: 10, centerHeading: 0, file: 'inset/s1.jpg', lo: 'inset-lo/s1.jpg' });
P.push({ id: 'tip', s: 1050, heading: 0, centerHeading: 33, headingTrusted: false, contributor: true, credit: 'A. Photographer', file: 'inset/t.jpg', lo: 'inset-lo/t.jpg' });
const IX = insetIndex(P);
const idOf = (x) => (x ? IX.entries[x.j].id : null);

test('the panorama nearest s, a spur panorama at its way back too', () => {
  assert.equal(idOf(nearestInset(IX, 0)), 'a0');
  assert.equal(idOf(nearestInset(IX, 29)), 'a20');
  assert.equal(idOf(nearestInset(IX, 31)), 'a40');
  assert.equal(nearestInset(IX, 31).d, 9);
  assert.equal(idOf(nearestInset(IX, 750)), 'a600', 'in the gap: the nearer end (150 m back)');
  assert.equal(nearestInset(IX, 750).d, 150);
  assert.equal(idOf(nearestInset(IX, 1068)), 'spur1', 'on the way back along the spur: its sBack');
  assert.equal(nearestInset(IX, 1068).d, 2);
  assert.equal(nearestInset(insetIndex([]), 5), null);
});

test('it looks the way the tourer travels; a panorama with an unknown north at its own centre', () => {
  const a = IX.entries[0];
  assert.equal(insetYaw(a, 1), 90);
  assert.equal(insetYaw(a, -1), 270);
  assert.equal(insetYaw(P.find((p) => p.id === 'tip'), 1), 33);
  assert.equal(insetYaw(P.find((p) => p.id === 'tip'), -1), 33);
});

test('the inset fades out where no panorama lies within 50 m, never showing a stale one', () => {
  const pk = createInsetPicker(IX);
  assert.equal(idOf(pk.pick(600, 10, 0)), 'a600');
  assert.equal(idOf(pk.pick(640, 10, 100)), 'a600', '40 m on: still within reach');
  assert.equal(pk.pick(600 + INSET_MAX_M + 1, 10, 200), null, 'past 50 m: off');
  assert.equal(pk.pick(750, 10, 300), null);
  assert.equal(idOf(pk.pick(860, 10, 400)), 'b900', 'back within 50 m of the next one');
});

test('above 15 m/s it switches at most every 333 ms (about 3 a second); slower, at once', () => {
  const pk = createInsetPicker(IX);
  let now = 0;
  const shown = [];
  // 25 m/s over 400 m at 60 frames a second: about 20 panoramas passed in 16 s.
  for (let s = 0; s <= 400; s += 25 / 60, now += 1000 / 60) shown.push({ now, id: idOf(pk.pick(s, 25, now)) });
  const changes = shown.filter((x, i) => i > 0 && x.id !== shown[i - 1].id);
  for (let i = 1; i < changes.length; i += 1) assert.ok(changes[i].now - changes[i - 1].now >= INSET_SWITCH_MS - 1e-6, `switches ${changes[i - 1].now} and ${changes[i].now}`);
  assert.ok(changes.length >= 15, `it keeps up (${changes.length} switches)`);
  // 60 m/s: 3 a second at most however many it passes.
  const fast = createInsetPicker(IX);
  let n = 0;
  let prev = null;
  now = 0;
  for (let s = 0; s <= 600; s += 60 / 60, now += 1000 / 60) {
    const id = idOf(fast.pick(s, 60, now));
    if (id !== prev) n += 1;
    prev = id;
  }
  assert.ok(n <= Math.ceil((now / 1000) * 3) + 1, `${n} switches in ${(now / 1000).toFixed(1)} s`);
  // Slow (5 m/s): every nearest at once.
  const slow = createInsetPicker(IX);
  assert.equal(idOf(slow.pick(0, 5, 0)), 'a0');
  assert.equal(idOf(slow.pick(11, 5, 10)), 'a20');
});

test('a panorama not loaded yet keeps the one shown (within reach), else nothing', () => {
  const pk = createInsetPicker(IX);
  const loaded = new Set([0]);
  const ready = (j) => loaded.has(j);
  assert.equal(idOf(pk.pick(0, 5, 0, ready)), 'a0');
  assert.equal(idOf(pk.pick(15, 5, 100, ready)), 'a0', 'a20 not loaded: a0 stays (15 m)');
  assert.equal(pk.pick(55, 5, 200, ready), null, 'a0 out of reach and a60 not loaded: off');
  loaded.add(3);
  assert.equal(idOf(pk.pick(55, 5, 300, ready)), 'a60');
});

test('what to load: the one at s, then where the next switches land, then the next two along the way', () => {
  const w = insetWants(IX, 100, 1, 25).map((j) => IX.entries[j].id);
  assert.equal(w[0], 'a100');
  assert.ok(w.includes('a120') && w.includes('a140'), w.join());
  const back = insetWants(IX, 100, -1, 0).map((j) => IX.entries[j].id);
  assert.deepEqual(back, ['a100', 'a80', 'a60']);
  assert.deepEqual(insetWants(IX, 750, 1, 10), [], 'nothing within reach in the gap');
});

test('the status line carries the next stop, its distance and time; held, the stop held', () => {
  const S = [0, 100, 2000, 2100];
  const tr = createTrack({ layout: 'drone-led', panos: S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 90, file: `p/${i}.jpg` })),
    steps: S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: s1 - S[i], ...(s1 - S[i] > 60 ? { far: true } : {}) })),
    stops: [{ i: 0, title: 'Fermor House', s: 100, pano: 1, narrationS: 2 }, { i: 1, title: 'Leuktron Castle', s: 2100, pano: 3, narrationS: 2 }], clip: { frames: 81, fps: 16 } });
  assert.equal(nextStopLine(tr, 300, 1, 10, 10), 'next stop Leuktron Castle · 1.8 km · about 3 min');
  assert.equal(nextStopLine(tr, 100, 1, 0, 10, { held: 0 }), 'at Fermor House');
});
