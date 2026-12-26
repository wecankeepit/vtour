import assert from 'node:assert/strict';
import test from 'node:test';

import { createDroneSource, segAt, wantedSegs, AHEAD_S, BEHIND_S, MAX_INFLIGHT } from '../src/view/droneSource.js';

const tick = () => new Promise((r) => setImmediate(r));
const settle = async (n = 6) => { for (let i = 0; i < n; i += 1) await tick(); };

// A stand-in MediaSource and SourceBuffer: one operation at a time, updateend after a tick.
class FakeSB extends EventTarget {
  constructor() { super(); this.updating = false; this.log = []; this.mode = ''; }
  appendBuffer(buf) {
    if (this.updating) throw new Error('InvalidStateError');
    this.updating = true;
    this.log.push(['append', buf.tag]);
    setImmediate(() => { this.updating = false; this.dispatchEvent(new Event('updateend')); });
  }
  remove(a, b) {
    if (this.updating) throw new Error('InvalidStateError');
    this.updating = true;
    this.log.push(['remove', a, b]);
    setImmediate(() => { this.updating = false; this.dispatchEvent(new Event('updateend')); });
  }
}
class FakeMS extends EventTarget {
  static isTypeSupported() { return true; }
  constructor() {
    super();
    this.readyState = 'closed';
    this.sb = null;
    setImmediate(() => { this.readyState = 'open'; this.dispatchEvent(new Event('sourceopen')); });
  }
  addSourceBuffer() { this.sb = new FakeSB(); return this.sb; }
  endOfStream() { this.readyState = 'ended'; }
}

// 40 segments of 4 s.
const SEGS = { format: 'fmp4', mime: 'video/mp4; codecs="avc1.64001f"', init: 'drone/seg/init.mp4',
  files: Array.from({ length: 40 }, (_, i) => `drone/seg/${String(i).padStart(4, '0')}.m4s`), starts: Array.from({ length: 40 }, (_, i) => i * 4), durationS: 160 };

function setup({ autoAnswer = true } = {}) {
  const origCreate = URL.createObjectURL;
  URL.createObjectURL = () => 'blob:fake';
  const URLrevoke = URL.revokeObjectURL;
  URL.revokeObjectURL = () => {};
  const fetches = [];
  const fetchBuf = (u, { signal }) => new Promise((resolve, reject) => {
    const f = { u, signal, resolve: () => resolve({ tag: u }), reject };
    fetches.push(f);
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    if (autoAnswer) setImmediate(f.resolve);
  });
  const video = { src: '', currentTime: 0, buffered: { length: 0 } };
  const src = createDroneSource(video, SEGS, { fileUrl: async (p) => p, fetchBuf, MS: FakeMS });
  const restore = () => { URL.createObjectURL = origCreate; URL.revokeObjectURL = URLrevoke; };
  return { src, video, fetches, restore, sb: () => src.mediaSource.sb };
}

test('drone segments: which segment holds a time, and the window ahead', () => {
  assert.equal(segAt(SEGS.starts, 0), 0);
  assert.equal(segAt(SEGS.starts, 7.9), 1);
  assert.equal(segAt(SEGS.starts, 8), 2);
  assert.equal(segAt(SEGS.starts, 999), 39);
  assert.deepEqual(wantedSegs(SEGS.starts, 10, 12), [2, 3, 4, 5]);
});

test('drone source: the video plays a blob URL; init first, then the window ahead in order, two loads at a time', async () => {
  const { src, video, fetches, restore, sb } = setup({ autoAnswer: false });
  assert.equal(video.src, 'blob:fake', 'never a storage URL');
  await settle();
  src.update(0);
  await settle();
  const segFetches = () => fetches.filter((f) => !f.u.includes('init')).length;
  assert.equal(fetches[0].u, SEGS.init);
  assert.equal(segFetches(), MAX_INFLIGHT, 'two segment loads at once');
  // Answer in reverse: appended in order all the same, init first.
  fetches[2].resolve();
  fetches[1].resolve();
  await settle();
  assert.deepEqual(sb().log, [], 'nothing before the init');
  fetches[0].resolve();
  await settle();
  assert.deepEqual(sb().log.map((x) => x[1]), [SEGS.init, SEGS.files[0], SEGS.files[1]]);
  // The window fills as loads finish: through AHEAD_S, never beyond.
  for (let k = 0; k < 20; k += 1) {
    src.update(0);
    await settle();
    for (const f of fetches) f.resolve();
    await settle();
  }
  const loaded = new Set(fetches.map((f) => f.u));
  const last = Math.floor(AHEAD_S / 4);
  assert.ok(loaded.has(SEGS.files[last]) && !loaded.has(SEGS.files[last + 1]), `through segment ${last} only`);
  restore();
});

test('drone source: a jump aborts what is no longer wanted and loads from the new place; old segments are removed', async () => {
  const { src, fetches, restore, sb } = setup({ autoAnswer: false });
  await settle();
  src.update(0);
  await settle();
  fetches[0].resolve(); // init
  await settle();
  const before = fetches.filter((f) => !f.u.includes('init'));
  src.update(100); // a minimap jump
  await settle();
  assert.ok(before.every((f) => f.signal.aborted), 'the old window\'s loads are aborted');
  const after = fetches.filter((f) => !f.signal.aborted && !f.u.includes('init'));
  assert.deepEqual(after.map((f) => f.u), [SEGS.files[25], SEGS.files[26]]);
  for (const f of after) f.resolve();
  await settle();
  assert.deepEqual(sb().log.slice(-2).map((x) => x[1]), [SEGS.files[25], SEGS.files[26]]);
  restore();
});

test('drone source: segments far behind are removed; pause aborts every load and resume carries on', async () => {
  const { src, fetches, restore, sb } = setup();
  await settle();
  for (let t = 0; t <= 60; t += 4) {
    src.update(t);
    await settle(10);
  }
  const removes = sb().log.filter((x) => x[0] === 'remove');
  assert.ok(removes.length >= 1, 'something removed');
  assert.ok(removes.every((r) => r[2] <= 60 - BEHIND_S + 4), `only what is over ${BEHIND_S} s behind: ${JSON.stringify(removes)}`);
  // Pause with loads in flight: all aborted, nothing new while paused.
  const slow = setup({ autoAnswer: false });
  await settle();
  slow.src.update(0);
  await settle();
  const n = slow.fetches.length;
  slow.src.pause();
  assert.ok(slow.fetches.every((f) => f.signal.aborted), 'every segment fetch aborted (that frees the host)');
  slow.src.update(10);
  await settle();
  assert.equal(slow.fetches.length, n, 'nothing new while paused');
  slow.src.resume();
  slow.src.update(10);
  await settle();
  assert.ok(slow.fetches.length > n, 'loads again after resume');
  slow.restore();
  void fetches;
  restore();
});

test('drone source: no Media Source in this browser, or no segments: none (the panel says so)', () => {
  const video = { src: '' };
  assert.equal(createDroneSource(video, SEGS, { fileUrl: async (p) => p, fetchBuf: async () => ({}), MS: null }), null);
  assert.equal(createDroneSource(video, null, { fileUrl: async (p) => p, fetchBuf: async () => ({}), MS: FakeMS }), null);
  assert.equal(video.src, '', 'the video was never pointed anywhere');
});
