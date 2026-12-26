import assert from 'node:assert/strict';
import test from 'node:test';

import { SPEEDS, offeredSpeeds, speedLadder, defaultRideIdx, ladderIdx, speedText } from '../src/tour/speeds.js';
import { timeMapOf, filmsOf, filmKeyFor } from '../src/tour/films.js';
import { createTrack } from '../src/tour/track.js';
import { createTour, press, update, rideEntry, rideSpeed, rideAccel, rideEaseM } from '../src/tour/controller.js';
import { rideStatus } from '../src/input/controls.js';

// worker2's shape (2026-11-22): Kardamyli flown at 10 m/s (no walking: its rate would be 0.14).
const KARD = [
  { key: 'slowDrive', label: 'Slow driving', kmh: 30, mps: 8.333, film: 'base', rate: 0.8333, default: true },
  { key: 'fastDrive', label: 'Fast driving', kmh: 100, mps: 27.778, film: 'fastDrive', rate: 1 },
  { key: 'slowPlane', label: 'Slow airplane', kmh: 250, mps: 69.444, film: 'slowPlane', rate: 1 },
  { key: 'fastPlane', label: 'Fast airplane', kmh: 900, mps: 250, film: 'fastPlane', rate: 1 },
];

test('the five speeds, in km/h and m/s', () => {
  assert.deepEqual(SPEEDS.map((x) => [x.label, x.kmh]), [['Walking', 5], ['Slow driving', 30], ['Fast driving', 100], ['Slow airplane', 250], ['Fast airplane', 900]]);
  assert.ok(Math.abs(SPEEDS[4].mps - 250) < 1e-9);
});

test('a long tour offers what its manifest lists (no walking), starts slow driving; backwards slow driving only', () => {
  const off = offeredSpeeds({ speeds: KARD });
  assert.deepEqual(off.map((x) => x.key), ['slowDrive', 'fastDrive', 'slowPlane', 'fastPlane']);
  const L = speedLadder(off);
  assert.deepEqual(L.map((x) => `${x.key}:${Math.sign(x.v)}`), ['slowDrive:-1', 'stand:0', 'slowDrive:1', 'fastDrive:1', 'slowPlane:1', 'fastPlane:1']);
  assert.equal(L[defaultRideIdx(L)].key, 'slowDrive');
  assert.equal(speedText(L[ladderIdx(L, 'fastDrive')]), 'Fast driving 100 km/h');
  assert.equal(speedText(L[0]), 'Slow driving back 30 km/h');
  // A short one: walking first, the default; backwards walking and slow driving.
  const S = speedLadder(offeredSpeeds({ speeds: [{ key: 'walk', film: 'base', rate: 0.46 }, { key: 'slowDrive', film: 'slowDrive', rate: 1 }, { key: 'fastPlane', film: 'fastPlane', rate: 1 }] }));
  assert.deepEqual(S.map((x) => `${x.key}:${Math.sign(x.v)}`), ['slowDrive:-1', 'walk:-1', 'stand:0', 'walk:1', 'slowDrive:1', 'fastPlane:1']);
  assert.equal(S[defaultRideIdx(S)].key, 'walk');
  // No manifest.speeds (older tours): walking to fast driving on the base film.
  assert.deepEqual(offeredSpeeds({}).map((x) => `${x.key}/${x.film}`), ['walk/base', 'slowDrive/base', 'fastDrive/base']);
});

test('+ and − step through the tour\'s speeds; the readout names them in km/h', () => {
  const S = [0, 1000, 2000, 3000];
  const man = { layout: 'drone-led', speeds: KARD, panos: S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 90, file: 'x' })),
    steps: S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: 1000, far: true })), stops: [], clip: { frames: 81, fps: 16 } };
  const t = createTour(createTrack(man));
  assert.equal(rideEntry(t).key, 'slowDrive');
  press(t, ' ');
  assert.equal(rideStatus(t).label, 'Slow driving 30 km/h');
  for (const k of ['fastDrive', 'slowPlane', 'fastPlane', 'fastPlane']) {
    press(t, '+');
    assert.equal(rideEntry(t).key, k);
  }
  assert.equal(rideStatus(t).label, 'Fast airplane 900 km/h');
  // Drone-led, moving off from rest is at the asked speed at once (the owner 2026-11-24), and held.
  for (let k = 0; k < 2 * 30; k += 1) update(t, 1 / 30);
  assert.ok(Math.abs(t.v - 250) < 0.5 && t.s < 3000, `at speed: ${t.v} at ${t.s}`);
  assert.ok(rideAccel(250) > 30 && rideEaseM(250) >= 500, 'an airplane gets going and eases in over seconds, not 80 s');
  for (let k = 0; k < 6; k += 1) press(t, '-');
  assert.equal(rideSpeed(t) < 0, true);
  assert.equal(rideEntry(t).key, 'slowDrive', 'backwards: slow driving at most');
});

test('a speed film\'s clock maps to the base film\'s and back; stops (dwells) at 1x', () => {
  // factor 10 while moving, a dwell 100-110 s base held at 1x.
  const m = timeMapOf([[0, 0], [100, 10], [110, 20], [200, 29]]);
  assert.equal(m.toFilm(50), 5);
  assert.equal(m.toFilm(105), 15, 'in the dwell: 1x');
  assert.equal(m.toFilm(150), 20 + 40 / 10);
  for (const tb of [0, 33.3, 100, 104.2, 110, 187]) assert.ok(Math.abs(m.toBase(m.toFilm(tb)) - tb) < 1e-9);
  const id = timeMapOf(null);
  assert.equal(id.toFilm(42), 42);
  assert.equal(id.toBase(42), 42);
  const man = { drone: { fps: 30, segments: { files: ['a'] }, films: { fastDrive: { factor: 2.78, segments: { files: ['b'] }, timeMap: [[0, 0], [278, 100]] }, broken: { segments: {} } } } };
  const films = filmsOf(man);
  assert.deepEqual([...films.keys()], ['base', 'fastDrive']);
  assert.equal(filmKeyFor(films, { film: 'fastDrive' }), 'fastDrive');
  assert.equal(filmKeyFor(films, { film: 'fastPlane' }), 'base', 'a film the tour has not got: the base film');
  assert.equal(filmKeyFor(films, { film: 'base' }), 'base');
});

test('a fast airplane eases into a stop in seconds, not a crawl', () => {
  const S = [0, 2000, 2010];
  const man = { layout: 'drone-led', speeds: KARD, panos: S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 90, file: 'x' })),
    steps: [{ i: 0, a: 0, b: 1, s0: 0, s1: 2000, gapM: 2000, far: true }, { i: 1, a: 1, b: 2, s0: 2000, s1: 2010, gapM: 10 }],
    stops: [{ i: 0, title: 'Far', s: 2000, pano: 1, narrationS: 2 }], clip: { frames: 81, fps: 16 } };
  const t = createTour(createTrack(man));
  press(t, ' ');
  for (let k = 0; k < 3; k += 1) press(t, '+');
  assert.equal(rideEntry(t).key, 'fastPlane');
  let at = null;
  for (let k = 0; k < 60 * 30 && at == null; k += 1) if (update(t, 1 / 30).some((e) => e.type === 'stopArrive')) at = k / 30;
  assert.ok(at != null && at < 20, `arrived after ${at} s (2 km at up to 900 km/h)`);
  assert.equal(t.s, 2000);
});
