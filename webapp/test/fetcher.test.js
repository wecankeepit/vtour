import assert from 'node:assert/strict';
import test from 'node:test';

import { createFetcher, FetchTimeout } from '../src/net/fetcher.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// A fake storage host: each request waits until the test answers it (or hangs), and records whether
// its connection was given back (the request's signal aborted, or its body read to the end).
function host() {
  const reqs = [];
  const fetchFn = (url, { signal }) => new Promise((resolve, reject) => {
    const r = { url, signal, open: true, answer: null };
    reqs.push(r);
    signal.addEventListener('abort', () => { r.open = false; reject(Object.assign(new Error('aborted'), { name: 'AbortError' })); });
    r.answer = ({ status = 200, chunks = ['ok'], hangAfter = false } = {}) => {
      let i = 0;
      resolve({
        ok: status < 400, status, headers: { get: () => 'application/octet-stream' },
        body: { getReader: () => ({ read: () => new Promise((res, rej) => {
          signal.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' })));
          if (i < chunks.length) res({ done: false, value: new TextEncoder().encode(chunks[i++]) });
          else if (!hangAfter) { r.open = false; res({ done: true }); }
        }) }) },
      });
    };
  });
  return { reqs, fetchFn, open: () => reqs.filter((r) => r.open).length };
}

test('fetcher: at most 4 requests at a time, the most urgent first', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, headerMs: 5000, stallMs: 5000 });
  const got = [];
  for (let i = 0; i < 6; i += 1) f.blob(`/f${i}`, { priority: 5 }).then(() => got.push(i));
  f.blob('/urgent', { priority: 0 }).then(() => got.push('u'));
  await sleep(5);
  assert.equal(h.reqs.length, 4, 'four on the wire');
  assert.equal(f.snapshot().queued, 3);
  h.reqs[0].answer();
  await sleep(10);
  assert.equal(h.reqs[4].url, '/urgent', 'the urgent one takes the freed slot');
  for (const r of h.reqs) if (r.open && r.answer) r.answer();
  await sleep(10);
  for (const r of h.reqs) if (r.open && r.answer) r.answer();
  await sleep(10);
  assert.equal(got.length, 7);
  assert.equal(f.stats.maxActive, 4);
});

test('fetcher: no headers in time: the request is aborted (its connection freed) and asked again, then fails', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, headerMs: 30, stallMs: 30, retries: 1 });
  const t0 = Date.now();
  await assert.rejects(f.blob('/hang', { label: 'pano 7' }), (e) => e instanceof FetchTimeout && /pano 7/.test(e.message));
  assert.equal(h.reqs.length, 2, 'one retry');
  assert.equal(h.open(), 0, 'both connections given back');
  assert.ok(Date.now() - t0 >= 1000, 'after a backoff');
  assert.equal(f.activeCount, 0);
  assert.equal(f.stats.timeouts, 2);
});

test('fetcher: a body that stops mid-way is aborted after the stall time; a slow but moving one is not', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, headerMs: 200, stallMs: 40, retries: 0 });
  const p = f.blob('/clip', { label: 'clip 9' });
  await sleep(5);
  h.reqs[0].answer({ chunks: ['a', 'b'], hangAfter: true });
  await assert.rejects(p, FetchTimeout);
  assert.equal(h.open(), 0);
  const q = f.blob('/ok');
  await sleep(5);
  h.reqs[1].answer({ chunks: ['x'.repeat(1000)] });
  assert.equal((await q).size, 1000);
});

test('fetcher: the caller cancels: the connection is freed at once and the next request starts', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, maxActive: 1, headerMs: 5000, stallMs: 5000 });
  const ctl = new AbortController();
  const a = f.blob('/passed', { signal: ctl.signal });
  const b = f.blob('/next');
  await sleep(5);
  assert.equal(h.reqs.length, 1);
  ctl.abort();
  await assert.rejects(a, (e) => e.name === 'AbortError');
  await sleep(5);
  assert.equal(h.reqs[0].open, false);
  assert.equal(h.reqs[1].url, '/next');
  h.reqs[1].answer();
  await b;
  // Cancelled while still queued: never sent.
  const c2 = new AbortController();
  const busy = f.blob('/busy');
  const queued = f.blob('/queued', { signal: c2.signal });
  c2.abort();
  await assert.rejects(queued, (e) => e.name === 'AbortError');
  await sleep(5);
  h.reqs[2].answer();
  await busy;
  assert.equal(h.reqs.length, 3, '/queued never went out');
});

test('fetcher: a 404 is not retried; a slot job that does not settle gives its slot back at its deadline', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, headerMs: 5000, stallMs: 5000, maxActive: 2 });
  const p = f.blob('/missing');
  await sleep(5);
  h.reqs[0].answer({ status: 404 });
  await assert.rejects(p, (e) => e.status === 404);
  assert.equal(h.reqs.length, 1);
  let settle;
  const s = f.slot(() => new Promise((r) => { settle = r; }), { label: 'getDownloadURL', deadlineMs: 30 });
  await assert.rejects(s, FetchTimeout);
  assert.equal(f.activeCount, 0, 'its slot is back at the deadline (seen live: four stuck lookups pinned all four slots)');
  assert.equal(f.stats.zombies, 1);
  const next = f.blob('/after');
  await sleep(5);
  assert.equal(h.reqs[h.reqs.length - 1].url, '/after', 'the next request goes out at once');
  h.reqs[h.reqs.length - 1].answer();
  await next;
  settle('url'); // settling late changes nothing
  await sleep(5);
  assert.equal(f.activeCount, 0);
});

test('fetcher: consecutive timeouts count until a request answers (the drone film is detached at 3)', async () => {
  const h = host();
  const f = createFetcher({ fetchFn: h.fetchFn, headerMs: 20, stallMs: 20, retries: 0 });
  await assert.rejects(f.blob('/a'), FetchTimeout);
  await assert.rejects(f.blob('/b'), FetchTimeout);
  assert.equal(f.stats.consecutiveTimeouts, 2);
  const ok = f.blob('/c');
  await sleep(5);
  h.reqs[2].answer();
  await ok;
  assert.equal(f.stats.consecutiveTimeouts, 0);
});
