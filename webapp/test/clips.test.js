import assert from 'node:assert/strict';
import test from 'node:test';

import { createClipPlayer, STALL_MS, IDLE_MS } from '../src/view/clips.js';

// A stand-in <video>: src, load(), play()/pause(), readyState / networkState set by the test, and
// the 'loadeddata' / 'error' events dispatched by it.
function fakeVideo() {
  const el = new EventTarget();
  const attrs = new Map();
  Object.assign(el, {
    readyState: 0, networkState: 0, paused: true, ended: false, seeking: false, currentTime: 0, duration: 5, playbackRate: 1,
    dataset: {}, classList: { on: false, add() { this.on = true; }, remove() { this.on = false; } },
    loads: 0,
    load() { this.loads += 1; this.readyState = 0; this.networkState = attrs.has('src') ? 2 : 0; },
    play() { this.paused = false; return Promise.resolve(); },
    pause() { this.paused = true; },
    getAttribute: (k) => attrs.get(k) ?? null,
    removeAttribute: (k) => attrs.delete(k),
  });
  Object.defineProperty(el, 'src', { get: () => attrs.get('src') ?? '', set: (v) => attrs.set('src', v) });
  el.frame = () => { el.readyState = 4; el.networkState = 1; el.dispatchEvent(new Event('loadeddata')); };
  return el;
}

function setup(n = 3) {
  let t = 0;
  const els = Array.from({ length: n }, fakeVideo);
  const p = createClipPlayer(els, { now: () => t });
  const elOf = (u) => els.find((e) => e.src === u);
  return { p, els, elOf, at: (x) => { t = x; } };
}

test('clips: loads the wanted clips into free elements; drive shows one only once it has a frame', () => {
  const { p, elOf } = setup();
  p.sync(['a', 'b']);
  assert.ok(p.has('a') && p.has('b'));
  assert.equal(p.drive('a', 1, 1), false, 'loading: the caller shows a pano');
  elOf('a').frame();
  assert.equal(p.drive('a', 1, 1), true);
  assert.equal(p.shownUrl(), 'a');
  assert.equal(elOf('a').currentTime, 1);
  // Superseded: 'b' is no longer wanted and is freed at once; 'a' (shown) stays.
  p.sync(['c']);
  assert.ok(!p.has('b') && p.has('a') && p.has('c'));
  assert.equal(p.stats.aborted, 1);
});

test('clips: an error is retried after a growing backoff and never blocks the clips after it', () => {
  const { p, elOf, at } = setup();
  p.sync(['a', 'b']);
  elOf('a').dispatchEvent(new Event('error'));
  assert.ok(!p.has('a'));
  p.sync(['a', 'b', 'c']);
  assert.ok(!p.has('a'), 'within the backoff: not yet');
  assert.ok(p.has('b') && p.has('c'), 'the later clips load meanwhile');
  at(1001);
  p.sync(['a', 'b']);
  assert.ok(p.has('a'), 'asked again after 1 s');
  elOf('a').dispatchEvent(new Event('error'));
  at(2000);
  p.sync(['a', 'b']);
  assert.ok(!p.has('a'), 'the second try waits 2 s');
  at(3002);
  p.sync(['a', 'b']);
  assert.ok(p.has('a'));
  elOf('a').frame();
  assert.equal(p.failed.has('a'), false, 'a frame clears the backoff');
});

test('clips: a load with no frame after STALL_MS is dropped and asked again', () => {
  const { p, at } = setup();
  p.sync(['a']);
  at(STALL_MS + 1);
  p.sync(['a']);
  assert.equal(p.stats.stalls, 1);
  assert.ok(!p.has('a'));
  at(STALL_MS + 1100);
  p.sync(['a']);
  assert.ok(p.has('a'));
});

test('clips: an element that lost its frame while the browser stopped fetching is reloaded (the Walk freeze)', () => {
  const { p, elOf, at } = setup();
  p.sync(['a', 'b']);
  elOf('a').frame();
  assert.equal(p.drive('a', 0.5, 0.3), true);
  // A seek leaves it at HAVE_METADATA with nothing being fetched: drive shows a pano...
  const a = elOf('a');
  a.readyState = 1;
  a.networkState = 1;
  at(100);
  p.sync(['a', 'b']);
  assert.equal(p.drive('a', 0.6, 0.3), false);
  at(100 + IDLE_MS - 10);
  p.sync(['a', 'b']);
  assert.ok(p.has('a'), 'a short gap is left to the browser');
  // ... and after IDLE_MS of that it is dropped and loaded again (not left stuck for the whole step).
  at(100 + IDLE_MS + 10);
  p.sync(['a', 'b']);
  assert.equal(p.stats.idle, 1);
  at(100 + IDLE_MS + 1100);
  p.sync(['a', 'b']);
  assert.ok(p.has('a'));
  elOf('a').frame();
  assert.equal(p.drive('a', 2, 0.3), true, 'its clip is shown again');
  // Lost its frame but still fetching (networkState loading): waited for.
  const a2 = elOf('a');
  a2.readyState = 1;
  a2.networkState = 2;
  at(20000);
  p.sync(['a', 'b']);
  at(20000 + IDLE_MS * 3);
  p.sync(['a', 'b']);
  assert.ok(p.has('a'));
  assert.equal(p.stats.idle, 1);
});

test('clips: with a fetcher, bytes come as a blob URL; freeing aborts the fetch and revokes the URL; a failed fetch backs off', async () => {
  let t = 0;
  const els = [fakeVideo(), fakeVideo()];
  const calls = [];
  const fetchBlob = (url, { signal }) => new Promise((resolve, reject) => {
    const c = { url, signal, resolve, reject };
    calls.push(c);
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  const p = createClipPlayer(els, { now: () => t, fetchBlob });
  p.sync(['steps/001.mp4', 'steps/002.mp4']);
  assert.equal(calls.length, 2);
  assert.ok(els.every((e) => e.src === ''), 'no element touches the network');
  calls[0].resolve(new Blob(['x']));
  await new Promise((r) => setImmediate(r));
  const a = els.find((e) => e.src.startsWith('blob:'));
  assert.ok(a, 'the element plays from a blob URL');
  // Passed: freed at once, its fetch aborted.
  p.sync(['steps/003.mp4']);
  assert.equal(calls[1].signal.aborted, true, 'the unfinished fetch is aborted');
  assert.equal(a.src, '', 'the blob is let go');
  // A failed fetch: dropped and asked again only after the backoff; later clips still load.
  const c3 = calls.find((c) => c.url === 'steps/003.mp4');
  c3.reject(new Error('FetchTimeout'));
  await new Promise((r) => setImmediate(r));
  assert.equal(p.stats.fetchErrors, 1);
  p.sync(['steps/003.mp4', 'steps/004.mp4']);
  assert.ok(!p.has('steps/003.mp4') && p.has('steps/004.mp4'));
  t = 1100;
  p.sync(['steps/003.mp4', 'steps/004.mp4']);
  assert.ok(p.has('steps/003.mp4'));
  // While the bytes are coming, the element's own stall rules wait (the fetcher has the timeouts).
  t = 60000;
  p.sync(['steps/003.mp4', 'steps/004.mp4']);
  assert.ok(p.has('steps/003.mp4') && p.has('steps/004.mp4'));
});
