import assert from 'node:assert/strict';
import test from 'node:test';

import { beamLength, beamRays, vfovOf, flashAlpha, smoothYaw, bearingOf, BEAM_LEN_M, FLASH_MS, YAW_TAU_S } from '../src/view/frustum.js';
import { GROUND_R, GROUND_MIN_RATIO } from '../src/view/instruments.js';
import { createGroundIndex, createTerrainGrid } from '../src/view/ground.js';
import { projectPoint } from '../src/tour/project.js';
import { offsetLatLon } from '../src/view/figure.js';

// drone.js asks whether the browser has requestVideoFrameCallback; node has neither it nor window.
globalThis.HTMLVideoElement ??= class {};
globalThis.window ??= { devicePixelRatio: 1 };
const { createDronePanel, figureShown } = await import('../src/view/drone.js');

const close = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;

test('the beam: a ground wedge along the look, as wide as its horizontal view, 400 m; looking steeply down, shorter', () => {
  assert.equal(BEAM_LEN_M, 400);
  assert.ok(close(vfovOf(90, 1), 90));
  const r = beamRays({ yaw: 90, hfov: 80, length: 400, n: 4 });
  // Looking east: the edges 40 degrees either side, out to 400 m, the first point at the shutter.
  assert.deepEqual(r.left[0].map((x) => Math.abs(x)), [0, 0, 0]);
  const L = r.left[4];
  const Rr = r.right[4];
  assert.ok(close(Math.hypot(L[0], L[1]), 400) && close((Math.atan2(L[0], L[1]) * 180) / Math.PI, 50), 'left edge at bearing 50');
  assert.ok(close((Math.atan2(Rr[0], Rr[1]) * 180) / Math.PI, 130), 'right edge at bearing 130');
  assert.ok(r.left[1][2] < 400 / 4, 'denser near the shutter');
  // Level or looking up: the whole wedge; looking so far down the top edge is below the horizon: shorter.
  assert.equal(beamLength({ pitch: 0, vfov: 50 }), 400);
  assert.equal(beamLength({ pitch: 30, vfov: 50 }), 400);
  const down = beamLength({ pitch: -60, vfov: 50 }); // the top edge 35 degrees down: meets the ground at 3.6 m
  assert.ok(close(down, Math.max(8, (2.5 / Math.tan((35 * Math.PI) / 180)) * 1.25 + 3)), `${down}`);
  assert.ok(down < 20);
});

test('the ground under the beam: the route\'s ground round about, by inverse distance', () => {
  // A road climbing from 0 to 100 m over 1 km northwards.
  const route = Array.from({ length: 101 }, (_, i) => [i * 10, 36.9 + (i * 10) / 111195, 22.2, i]);
  const g = createGroundIndex(route);
  assert.ok(Math.abs(g.at(36.9 + 500 / 111195, 22.2) - 50) < 1e-3, 'on the road: its own height');
  const beside = g.at(36.9 + 505 / 111195, 22.2 + 30 / (111195 * Math.cos((36.9 * Math.PI) / 180)));
  assert.ok(beside > 49.5 && beside < 51.5, `30 m beside it: about the road's height there (${beside})`);
  assert.ok(g.near(36.9 + 500 / 111195, 22.2 + 0.01) > 800, 'far from it: its distance');
});

// A drone 80 m up, 120 m south of the panorama, looking north and down at it (the Kardamyli heights).
const PANO = { id: 'p1', lat: 36.888, lon: 22.235, s: 400 };
const TOURER = offsetLatLon(36.888, 22.235, 0, 30, 0, 0);
const R = 6371008.8;
const cam = offsetLatLon(PANO.lat, PANO.lon, 0, 0, -120, 0);
const POSE = { t: 0, lat: cam.lat, lon: cam.lon, alt: 80, heading: 0, pitch: -33, roll: 0 };
const ROUTE = [[0, PANO.lat - (400 / R) * (180 / Math.PI), PANO.lon, 0], [1000, PANO.lat + (600 / R) * (180 / Math.PI), PANO.lon, 0]];
const HFOV = 72.04;
function canvasCtx() {
  const calls = [];
  const ctx = new Proxy({}, { get: (o, k) => (k in o ? o[k] : (...a) => { calls.push([k, ...a]); return { addColorStop() {} }; }), set: (o, k, v) => { o[k] = v; return true; } });
  return { ctx, calls };
}
function panel() {
  const { ctx, calls } = canvasCtx();
  const canvas = { clientWidth: 960, clientHeight: 540, width: 0, height: 0, getContext: () => ctx };
  const video = { style: {}, currentTime: 0, readyState: 4 };
  const d = createDronePanel(video, canvas, { sync: { poseAt: () => POSE }, route: ROUTE, hfov: HFOV });
  return { d, calls };
}
const LOOK = { ...PANO, yaw: 0, pitch: 0, hfov: 80, vfov: vfovOf(80, 16 / 9), trusted: true };
const px = (lat, lon, h) => {
  const p = projectPoint(POSE, lat, lon, h, HFOV, 960 / 540);
  return [p.x * 960, p.y * 540];
};

// The tourer's place on the test route (north-south through PANO's longitude): the ground compass's centre.
const ON_ROUTE = (s) => ({ lat: ROUTE[0][1] + (ROUTE[1][1] - ROUTE[0][1]) * (s / 1000), lon: PANO.lon });

test('the ground compass sits on the ground at the tourer route place, an ellipse in this oblique view, 70 px across', () => {
  const { d } = panel();
  const here = ON_ROUTE(430);
  d.draw(430, here, 'ride', { look: { ...LOOK, snap: true } });
  const f = figureShown();
  assert.equal(f.kind, 'compass');
  assert.equal(f.trusted, true);
  assert.equal(f.clamped, false);
  const [ex, ey] = px(here.lat, here.lon, 0.2);
  assert.ok(Math.abs(f.x - ex) < 0.5 && Math.abs(f.y - ey) < 0.5, `centre ${f.x},${f.y} vs ${ex},${ey}`);
  const [ax, ay] = px(PANO.lat, PANO.lon, 0.2);
  assert.ok(Math.hypot(f.x - ax, f.y - ay) > 1, 'not at the panorama');
  // The camera looks north and down: east lies across the screen (the major axis, GROUND_R), north up the
  // screen, foreshortened.
  const { E, N } = f.axes;
  assert.ok(Math.abs(E[0] - GROUND_R) < 0.6 && Math.abs(E[1]) < 0.6, `east across: ${E}`);
  assert.ok(Math.abs(N[0]) < 0.6 && N[1] < -GROUND_R * GROUND_MIN_RATIO && N[1] > -GROUND_R * 0.9, `north up, foreshortened: ${N}`);
  assert.equal(Math.max(f.hx, f.hy), GROUND_R);
  // The band: the inset's view about its yaw (north: up the screen); its bearing beside it.
  assert.equal(f.span, 80);
  assert.deepEqual(f.seams, []);
  assert.equal(f.bandAlpha, 1);
  assert.equal(f.text, '0° N');
  assert.ok(f.box.x < f.x - GROUND_R && f.box.x + f.box.w > f.x + GROUND_R + 20, `the box takes in the text: ${JSON.stringify(f.box)}`);
});

test('the band: three screens in the triptych with ticks where they meet, one screen for the single inset', () => {
  const { d } = panel();
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, hfov: 70, yaw: 100, snap: true, sweep: true } });
  let f = figureShown();
  assert.equal(f.span, 210);
  assert.deepEqual(f.seams, [65, 135]);
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, hfov: 70, yaw: 100, snap: true, sweep: false } });
  f = figureShown();
  assert.equal(f.span, 70);
  assert.deepEqual(f.seams, []);
});

test('riding at 25 m/s across panorama switches and a gap: the compass moves on smoothly, its shape eased', () => {
  const { d } = panel();
  let prev = null;
  let maxStep = 0;
  let maxShape = 0;
  for (let k = 0; k < 120; k += 1) {
    const s = 420 + (25 / 60) * k; // 60 frames a second, in the drone's frame
    const id = `p${Math.floor(k / 20)}`; // a new panorama every 20 frames (about 8 m)
    const gap = k >= 60 && k < 80; // no panorama within 50 m for a while
    d.draw(s, ON_ROUTE(s), 'ride', { look: gap ? null : { ...LOOK, id, yaw: k % 40 < 20 ? 0 : 6, lat: PANO.lat + k * 1e-6 }, dir: 1 });
    const f = figureShown();
    assert.equal(f.kind, 'compass', `frame ${k}`);
    if (gap) assert.equal(f.trusted, false, 'in a gap: no street view');
    if (gap) assert.equal(f.text, null, 'no bearing without a street view');
    if (prev) {
      maxStep = Math.max(maxStep, Math.hypot(f.x - prev.x, f.y - prev.y));
      maxShape = Math.max(maxShape, Math.abs(f.axes.N[1] - prev.axes.N[1]));
    }
    prev = f;
  }
  // 25/60 m a frame at a few px a metre here: well under 5 px; a jump to a panorama would be tens.
  assert.ok(maxStep < 5, `largest step ${maxStep.toFixed(2)} px`);
  assert.ok(maxShape < 1, `the shape changes by under a pixel a frame: ${maxShape.toFixed(2)}`);
});

test('no street view: the band fades out (and back in), the plain compass stays', async () => {
  const { d } = panel();
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, yaw: 40, snap: true } });
  assert.equal(figureShown().bandAlpha, 1);
  d.draw(430, ON_ROUTE(430), 'ride', { look: null });
  assert.ok(figureShown().bandAlpha > 0.9, 'eased, not cut');
  await new Promise((r) => setTimeout(r, 700));
  d.draw(430, ON_ROUTE(430), 'ride', { look: null });
  const f = figureShown();
  assert.equal(f.kind, 'compass', 'the compass stays');
  assert.ok(f.bandAlpha < 0.1, `faded: ${f.bandAlpha}`);
  assert.equal(f.yaw, 40, 'the band where it last was');
  assert.equal(f.text, null);
  // An untrusted north fades it the same way.
  const u = panel().d;
  u.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, trusted: false, yaw: 123 }, dir: 1 });
  assert.equal(figureShown().trusted, false);
  assert.equal(figureShown().bandAlpha, 0);
  assert.ok(Math.abs(figureShown().yaw - bearingOf([0, 1])) < 0.5, `along the route: ${figureShown().yaw}`);
});

test('the band yaw: smoothed over about 0.3 s while riding, at once for a drag; zooming narrows it', () => {
  assert.equal(YAW_TAU_S, 0.3);
  assert.ok(Math.abs(smoothYaw(0, 20, 1 / 60) - 20 * (1 - Math.exp(-1 / 18))) < 1e-9, 'a frame: a small part of the way');
  assert.ok(Math.abs(smoothYaw(0, 20, 0.3) - 20 * (1 - Math.exp(-1))) < 1e-9, 'one time constant: 63%');
  assert.ok(Math.abs(smoothYaw(350, 10, 10) - 10) < 1e-6, 'the short way round, there in the end');
  assert.equal(smoothYaw(0, 90, 0, { snap: true }), 90, 'a drag: at once');
  const { d } = panel();
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, yaw: 0, snap: true } });
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, yaw: 20, id: 'p2' }, dir: 1 }); // a riding switch, a moment later
  assert.ok(figureShown().yaw < 5, `not jumped to 20: ${figureShown().yaw}`);
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, yaw: -90, snap: true } }); // dragged at a stop
  assert.equal(figureShown().yaw, 270, 'a drag: followed at once');
  assert.equal(figureShown().text, '270° W');
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, yaw: -90, hfov: 30, snap: true } });
  assert.equal(figureShown().span, 30, 'zoomed in: narrower');
});

test('the shutter point behind the camera or off the frame: the compass clamped to the nearest edge, inset by its size', () => {
  const { d } = panel();
  // 400 m south of the panorama: behind a camera 120 m south of it looking north.
  d.draw(0, ON_ROUTE(0), 'ride', { look: LOOK });
  const f = figureShown();
  assert.equal(f.behind, true);
  assert.equal(f.clamped, true);
  assert.ok(Math.abs(f.y - (540 - f.hy - 12)) < 0.1, `on the bottom edge: ${f.y}`);
  assert.ok(f.x > f.hx && f.x < 960 - f.hx);
  // Far to the east (in front, off the frame's right).
  const east = offsetLatLon(PANO.lat, PANO.lon, 0, 2000, 300, 0);
  d.draw(430, east, 'ride', { look: LOOK });
  const g = figureShown();
  assert.equal(g.clamped, true);
  assert.ok(Math.abs(g.x - (960 - g.hx - 12)) < 0.1, `on the right edge: ${g.x}`);
});

test('the capture flash on each new photo while riding (the band), at most every 250 ms, none standing', async () => {
  const { d } = panel();
  d.draw(430, ON_ROUTE(430), 'ride', { look: LOOK, dir: 1 });
  assert.equal(figureShown().flash, 0, 'the first photo: nothing to flash from');
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, id: 'p2' }, dir: 1 });
  assert.ok(figureShown().flash > 0.9, 'a new photo: flash');
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, id: 'p3' }, dir: 1 });
  assert.equal(d.stats.flashes, 1, 'another within 250 ms: no second flash');
  await new Promise((r) => setTimeout(r, FLASH_MS + 30));
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, id: 'p3' }, dir: 1 });
  assert.equal(figureShown().flash, 0, 'faded after 300 ms');
  d.draw(430, ON_ROUTE(430), 'ride', { look: { ...LOOK, id: 'p4' }, dir: 0 });
  assert.equal(d.stats.flashes, 1, 'standing: no flash');
  assert.equal(flashAlpha(1000, 1000), 1);
});

test('the figure on request; the window keeps clear of the ground compass', () => {
  const { d } = panel();
  const here = ON_ROUTE(430);
  d.draw(430, here, 'ride', { look: LOOK, figure: true });
  assert.equal(figureShown().kind, 'figure', 'the old tram, behind the setting');
  d.draw(430, here, 'ride', { look: LOOK });
  const r = d.restPoint(0, { lat: PANO.lat + 0.0005, lon: PANO.lon }, 450, { lat: here.lat, lon: here.lon, s: 430, compass: true });
  const [ex, ey] = px(here.lat, here.lon, 0);
  assert.ok(r.avoid && Math.abs(r.avoid.x - ex) < 0.5 && Math.abs(r.avoid.y - ey) < 0.5 && Math.abs(r.avoid.r - (GROUND_R + 12)) < 1e-9, JSON.stringify(r.avoid));
  const fp = d.figurePx();
  assert.ok(Math.abs(fp.x - ex) < 1 && Math.abs(fp.y - ey) < 1 && Math.abs(fp.r - (GROUND_R + 12)) < 1e-9, JSON.stringify(fp));
});

test('the package terrain grid (worker2): bilinear on the lat/lon cells, no data left out, a mismatched buffer refused', () => {
  // 3 x 2 cells, rows from the south: heights 10, 20, 30 / 40, nodata, 60 (decimetres over offset 5 m).
  const H = { w: 3, h: 2, lat0: 36.9, lon0: 22.2, dLat: 0.001, dLon: 0.001, scaleM: 0.1, offsetM: 5, nodata: -32768, bytes: 12 };
  const buf = new ArrayBuffer(12);
  const dv = new DataView(buf);
  [50, 150, 250, 350, -32768, 550].forEach((x, i) => dv.setInt16(i * 2, x, true));
  const g = createTerrainGrid(H, buf);
  assert.ok(Math.abs(g.at(36.9, 22.2) - 10) < 1e-9, 'a cell centre: its height');
  assert.ok(Math.abs(g.at(36.9, 22.2005) - 15) < 1e-9, 'between two: halfway');
  assert.ok(Math.abs(g.at(36.9005, 22.2005) - (10 * 0.25 + 20 * 0.25 + 40 * 0.25) / 0.75) < 1e-9, 'the no-data cell left out');
  assert.equal(g.at(37.5, 22.2), null, 'outside the grid: none (the route ground stands in)');
  assert.equal(createTerrainGrid({ ...H, bytes: 14 }, buf), null, 'a truncated or wrong file: refused');
});

test('paused riding: the film holds on the frame of the key, not HOLD_AFTER_MS later; resumed, it plays at the place\'s rate at once', () => {
  const video = { style: {}, currentTime: 100, readyState: 4, paused: true, playbackRate: 1, buffered: { length: 1, start: () => 0, end: () => 1000 },
    play() { this.paused = false; return Promise.resolve(); }, pause() { this.paused = true; } };
  const canvas = { clientWidth: 960, clientHeight: 540, width: 0, height: 0, getContext: () => canvasCtx().ctx };
  const d = createDronePanel(video, canvas, { sync: { poseAt: () => POSE, droneTime: (s) => s / 10 }, route: ROUTE, hfov: HFOV });
  const dt = 1 / 60;
  let now = 0;
  let s = 1000; // film time 100: the video is there
  // Riding at 6 m/s: 0.6 film seconds a second.
  for (let k = 0; k < 60; k += 1) {
    s += 6 * dt;
    now += dt * 1000;
    video.currentTime = s / 10;
    d.update({ s, stop: null, dwellT: 0, moving: true, forward: true, held: false, rateHint: 0.6 }, dt, now);
  }
  assert.equal(video.paused, false, 'playing while riding');
  // Paused: the same update holds the film (it used to play on for a second after the place stopped).
  now += dt * 1000;
  d.update({ s, stop: null, dwellT: 0, moving: false, forward: true, held: true, rateHint: null }, dt, now);
  assert.equal(video.paused, true, 'held on the frame of the key');
  for (let k = 0; k < 30; k += 1) {
    now += dt * 1000;
    d.update({ s, stop: null, dwellT: 0, moving: false, forward: true, held: true, rateHint: null }, dt, now);
  }
  assert.equal(video.paused, true);
  // Resumed: playing on the first update, at the place's own rate (not working up to it from 0).
  s += 6 * dt;
  now += dt * 1000;
  d.update({ s, stop: null, dwellT: 0, moving: true, forward: true, held: false, rateHint: 0.6 }, dt, now);
  assert.equal(video.paused, false, 'playing on the first frame of the resume');
  assert.ok(Math.abs(video.playbackRate - 0.6) < 0.15, `at about its rate: ${video.playbackRate}`);
  // Not held (a walk between strides): it plays on a moment, as before.
  const v2 = { ...video, paused: false, play: video.play, pause: video.pause };
  const d2 = createDronePanel(v2, canvas, { sync: { poseAt: () => POSE, droneTime: (x) => x / 10 }, route: ROUTE, hfov: HFOV });
  let n2 = 0;
  for (let k = 0; k < 60; k += 1) { n2 += dt * 1000; d2.update({ s: 1000 + k * 0.1, stop: null, dwellT: 0, moving: true, forward: true }, dt, n2); }
  n2 += dt * 1000;
  d2.update({ s: 1006, stop: null, dwellT: 0, moving: false, forward: true }, dt, n2);
  assert.equal(v2.paused, false, 'unheld: still playing just after stopping (HOLD_AFTER_MS)');
});
