import assert from 'node:assert/strict';
import test from 'node:test';

import { createDroneSource } from '../src/view/droneSource.js';
import { createTrack } from '../src/tour/track.js';
import { betweenInfo } from '../src/tour/droneled.js';

// drone.js asks whether the browser has requestVideoFrameCallback; node has no HTMLVideoElement.
globalThis.HTMLVideoElement ??= class {};
const { createDronePanel, seekLanding, NUDGE_S, STALL_RESEEK_MS } = await import('../src/view/drone.js');

// The manager's case (2026-11-19, kardamyli-to-thalames, a jump back from the Fermor tip to Mourtzinos):
// the film parked at 71.92, readyState 1, buffered [[72.00, 132.00]], never playing.
const ranges = (...rs) => ({ length: rs.length, start: (i) => rs[i][0], end: (i) => rs[i][1] });

test('a seek a few frames before a buffered range lands on its start; elsewhere where asked', () => {
  const buf = ranges([72, 132]);
  assert.equal(seekLanding(buf, 71.92), 72, 'the exact case: 80 ms before the segment start');
  assert.equal(seekLanding(buf, 100), 100, 'inside: as asked');
  assert.equal(seekLanding(buf, 72 - NUDGE_S - 0.05), 72 - NUDGE_S - 0.05, 'further before: as asked (the source loads it)');
  assert.equal(seekLanding(ranges(), 10), 10);
});

function stuckFilm(target) {
  const video = { style: {}, currentTime: 71.92, readyState: 1, seeking: true, paused: false, playbackRate: 1,
    buffered: ranges([72, 132]), play: () => Promise.resolve(), pause() { this.paused = true; } };
  const canvas = { clientWidth: 400, clientHeight: 300, getContext: () => ({}) };
  const sync = { droneTime: () => target.t, poseAt: () => null };
  return { video, d: createDronePanel(video, canvas, { sync, route: [], hfov: 70 }) };
}

test('the watchdog: held at the stop the jump landed on, the stuck seek is redone onto the buffer after about a second', () => {
  const target = { t: 71.92 };
  const { video, d } = stuckFilm(target);
  const st = { s: 575, stop: 3, dwellT: 0.2, moving: false, forward: true };
  for (let now = 0; now < STALL_RESEEK_MS; now += 100) d.update(st, 0.1, now);
  assert.equal(video.currentTime, 71.92, 'left to finish for the first second');
  d.update(st, 0.1, STALL_RESEEK_MS);
  assert.equal(video.currentTime, 72, 'redone, landing on the buffered start');
  assert.equal(d.stats.stallReseeks, 1);
  assert.equal(d.stats.nudges, 1);
});

test('the watchdog: riding on with the film stuck, it seeks to where the tour is now; quiet once frames come', () => {
  const target = { t: 75 };
  const { video, d } = stuckFilm(target);
  const st = { s: 585, stop: null, dwellT: 0, moving: true, forward: true };
  let now = 0;
  for (; now <= STALL_RESEEK_MS; now += 100) {
    target.t += 0.1 * 4;
    d.update(st, 0.1, now);
  }
  assert.ok(Math.abs(video.currentTime - target.t) < 0.5, `at the tour's film time now (${video.currentTime} vs ${target.t})`);
  assert.ok(video.currentTime >= 72 && video.currentTime <= 132, 'inside the buffer');
  // The seek completes: frames again, no more re-seeks.
  video.seeking = false;
  video.readyState = 4;
  const n = d.stats.stallReseeks;
  for (let k = 0; k < 30; k += 1, now += 100) {
    target.t += 0.4;
    video.currentTime = target.t;
    d.update(st, 0.1, now);
  }
  assert.equal(d.stats.stallReseeks, n);
});

// The source: the segment the element waits on stays wanted (it was aborted once the tour rode on).
class FakeSB extends EventTarget {
  constructor() { super(); this.updating = false; this.log = []; }
  appendBuffer(buf) { this.updating = true; this.log.push(['append', buf.tag]); setImmediate(() => { this.updating = false; this.dispatchEvent(new Event('updateend')); }); }
  remove(a, b) { this.updating = true; this.log.push(['remove', a, b]); setImmediate(() => { this.updating = false; this.dispatchEvent(new Event('updateend')); }); }
}
class FakeMS extends EventTarget {
  static isTypeSupported() { return true; }
  constructor() { super(); this.readyState = 'closed'; setImmediate(() => { this.readyState = 'open'; this.dispatchEvent(new Event('sourceopen')); }); }
  addSourceBuffer() { this.sb = new FakeSB(); return this.sb; }
  endOfStream() { this.readyState = 'ended'; }
}
const SEGS = { mime: 'video/mp4', init: 'init.mp4', files: Array.from({ length: 60 }, (_, i) => `s${i}.m4s`), starts: Array.from({ length: 60 }, (_, i) => i * 4), durationS: 240 };
const settle = async (n = 8) => { for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r)); };

test('the drone source keeps loading the segment a waiting seek needs, and never removes it, after the tour rides on', async () => {
  const oc = URL.createObjectURL;
  URL.createObjectURL = () => 'blob:fake';
  const fetches = [];
  const fetchBuf = (u, { signal }) => new Promise((resolve, reject) => {
    fetches.push({ u, signal, resolve: () => resolve({ tag: u }) });
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  const video = { src: '', currentTime: 71.92, readyState: 1, buffered: ranges() };
  const src = createDroneSource(video, SEGS, { fileUrl: async (p) => p, fetchBuf, MS: FakeMS });
  await settle();
  src.update(71.92); // the jump back
  await settle();
  const seg17 = () => fetches.filter((f) => f.u === 's17.m4s');
  assert.equal(seg17().length, 1, 'the segment holding 71.92 (68-72) is loading');
  src.update(76); // the tour rides on past it while the seek waits
  await settle();
  src.update(100);
  await settle();
  assert.ok(seg17().every((f) => !f.signal.aborted), 'not aborted while the element waits on it');
  for (const f of fetches) f.resolve();
  await settle();
  for (let k = 0; k < 6; k += 1) { src.update(100); await settle(); for (const f of fetches) f.resolve(); await settle(); }
  const sb = src.mediaSource.sb;
  assert.ok(sb.log.some((x) => x[0] === 'append' && x[1] === 's17.m4s'), 'appended');
  assert.ok(!sb.log.some((x) => x[0] === 'remove' && x[1] <= 71.92 && x[2] > 71.92), `never removed under the element: ${JSON.stringify(sb.log.filter((x) => x[0] === 'remove'))}`);
  // Once the element plays again, the old segment is just behind like any other.
  video.readyState = 4;
  video.currentTime = 100;
  src.update(100);
  await settle();
  URL.createObjectURL = oc;
});

test('the side card names the stop being held, not the next one', () => {
  const S = [0, 100, 200, 300];
  const tr = createTrack({ layout: 'drone-led', panos: S.map((s, i) => ({ i, id: `p${i}`, s, lat: 36.9, lon: 22.2 + s * 1e-5, heading: 90, file: `p/${i}.jpg` })),
    steps: S.slice(1).map((s1, i) => ({ i, a: i, b: i + 1, s0: S[i], s1, gapM: 100 })),
    stops: [{ i: 0, title: 'Fermor House', s: 100, pano: 1, narrationS: 2 }, { i: 1, title: 'Leuktron Castle', s: 300, pano: 3, narrationS: 2 }], clip: { frames: 81, fps: 16 } });
  const held = betweenInfo(tr, 100, 1, 0, 4, { held: 0 });
  assert.equal(held.title, 'Fermor House');
  assert.equal(held.held, true);
  assert.equal(held.distText, 'here');
  const riding = betweenInfo(tr, 120, 1, 4, 4);
  assert.equal(riding.title, 'Leuktron Castle');
  assert.ok(!riding.held);
});
