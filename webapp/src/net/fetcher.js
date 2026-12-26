// Every request the player makes to the storage host goes through here (2026-11-12: the street view
// froze while every request to firebasestorage.googleapis.com hung: the browser's 6 connections to
// that host were all held, and new loads queued behind them for good). So:
//   - at most maxActive at a time (4: the drone film's own connection and a spare stay free), most
//     urgent first (priority, lower first; then first come);
//   - every byte request is a fetch with an AbortController: a deadline for the headers and a stall
//     timer reset by each chunk of the body; a request that times out is aborted (its connection
//     freed) and asked again after a growing backoff, up to `retries` times;
//   - a caller's own signal cancels it at once (a pano or clip passed: its connection freed);
//   - other work against the host (getDownloadURL) runs through the same slots with a deadline; at the
//     deadline its slot is given back whatever the work does (it settles in the background, counted
//     as a zombie): seen live, four getDownloadURL calls held all four slots for 150 s.
// snapshot() says what is in flight and for how long (window.__vtour.net on the live site).

export class FetchTimeout extends Error {
  constructor(what, ms) {
    super(`${what}: no answer in ${Math.round(ms / 1000)} s`);
    this.name = 'FetchTimeout';
  }
}
const abortError = () => Object.assign(new Error('aborted'), { name: 'AbortError' });
const backoffMs = (tries) => Math.min(15000, 1000 * 2 ** Math.max(0, tries - 1));

export function createFetcher({
  maxActive = 4, headerMs = 12000, stallMs = 8000, retries = 3, fetchFn = (...a) => fetch(...a),
  now = () => performance.now(), timers = globalThis,
} = {}) {
  const queue = []; // {job, priority, seq}
  const active = new Set(); // jobs holding a slot
  let seq = 0;
  // consecutiveTimeouts: timeouts since the last request that answered (the host looks stuck).
  const stats = { started: 0, done: 0, timeouts: 0, consecutiveTimeouts: 0, errors: 0, retried: 0, aborted: 0, bytes: 0, maxActive: 0, zombies: 0 };

  function pump() {
    while (active.size < maxActive && queue.length) {
      queue.sort((a, b) => a.priority - b.priority || a.seq - b.seq);
      const q = queue.shift();
      if (q.job.cancelled) continue;
      active.add(q.job);
      stats.maxActive = Math.max(stats.maxActive, active.size);
      q.job.t0 = now();
      stats.started += 1;
      q.job.release = () => {
        if (active.delete(q.job)) pump();
      };
      q.job.start().finally(() => q.job.release());
    }
  }

  /**
   * Run `work(signal)` in a slot. When it does not settle within deadlineMs the caller is answered
   * with a FetchTimeout and the slot is given back at once (the work settles in the background).
   * opts: {priority, label, deadlineMs, signal}.
   */
  function slot(work, { priority = 5, label = '', deadlineMs = 15000, signal } = {}) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) return reject(abortError());
      const job = { label, t0: 0, bytes: 0, cancelled: false };
      const onAbort = () => {
        job.cancelled = true;
        job.ctl?.abort();
        stats.aborted += 1;
        reject(abortError());
      };
      signal?.addEventListener('abort', onAbort, { once: true });
      job.start = () => {
        if (job.cancelled) return Promise.resolve();
        job.ctl = new AbortController();
        let timer = null;
        const p = Promise.resolve().then(() => work(job.ctl.signal, job));
        timer = timers.setTimeout(() => {
          stats.timeouts += 1;
          stats.consecutiveTimeouts += 1;
          stats.zombies += 1;
          job.ctl.abort();
          reject(new FetchTimeout(label || 'request', deadlineMs));
          job.release?.(); // the slot back now: never pinned by a call that does not answer
        }, deadlineMs);
        return p.then((v) => {
          timers.clearTimeout(timer);
          stats.done += 1;
          stats.consecutiveTimeouts = 0;
          resolve(v);
        }, (e) => {
          timers.clearTimeout(timer);
          if (!job.cancelled && e?.name !== 'AbortError') stats.errors += 1;
          reject(e);
        }).finally(() => signal?.removeEventListener('abort', onAbort));
      };
      queue.push({ job, priority, seq: (seq += 1) });
      pump();
    });
  }

  /** One attempt: fetch url with a header deadline and a body stall timer; resolves to a Blob. */
  function attempt(url, { priority, label, signal, init }) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) return reject(abortError());
      const job = { label, t0: 0, bytes: 0, cancelled: false };
      let timer = null;
      let timedOut = false;
      const arm = (ms) => {
        timers.clearTimeout(timer);
        timer = timers.setTimeout(() => {
          timedOut = true;
          stats.timeouts += 1;
          stats.consecutiveTimeouts += 1;
          job.ctl?.abort();
        }, ms);
      };
      const onAbort = () => {
        job.cancelled = true;
        timers.clearTimeout(timer);
        job.ctl?.abort();
        stats.aborted += 1;
        reject(abortError());
      };
      signal?.addEventListener('abort', onAbort, { once: true });
      job.start = async () => {
        if (job.cancelled) return;
        job.ctl = new AbortController();
        arm(headerMs);
        try {
          const r = await fetchFn(url, { ...init, signal: job.ctl.signal });
          if (!r.ok) throw Object.assign(new Error(`HTTP ${r.status}`), { status: r.status });
          arm(stallMs);
          const parts = [];
          if (r.body?.getReader) {
            const rd = r.body.getReader();
            for (;;) {
              const { done, value } = await rd.read();
              if (done) break;
              parts.push(value);
              job.bytes += value.byteLength;
              stats.bytes += value.byteLength;
              arm(stallMs);
            }
          } else parts.push(await r.arrayBuffer());
          timers.clearTimeout(timer);
          stats.done += 1;
          stats.consecutiveTimeouts = 0;
          resolve(new Blob(parts, { type: r.headers?.get?.('content-type') || '' }));
        } catch (e) {
          timers.clearTimeout(timer);
          if (job.cancelled) return;
          if (timedOut) reject(new FetchTimeout(label || url, job.bytes ? stallMs : headerMs));
          else {
            stats.errors += 1;
            reject(e);
          }
        } finally {
          signal?.removeEventListener('abort', onAbort);
        }
      };
      queue.push({ job, priority, seq: (seq += 1) });
      pump();
    });
  }

  /** GET url as a Blob, retried after timeouts and network errors (not after a 4xx). */
  async function blob(url, { priority = 5, label = '', signal, init, retries: n = retries } = {}) {
    for (let tries = 0; ; tries += 1) {
      try {
        return await attempt(url, { priority, label, signal, init });
      } catch (e) {
        const fatal = e?.name === 'AbortError' || (e?.status >= 400 && e?.status < 500 && e.status !== 408 && e.status !== 429);
        if (fatal || tries >= n) throw e;
        stats.retried += 1;
        await new Promise((r, j) => {
          const t = timers.setTimeout(r, backoffMs(tries + 1));
          signal?.addEventListener('abort', () => { timers.clearTimeout(t); j(abortError()); }, { once: true });
        });
      }
    }
  }

  return {
    blob,
    json: async (url, opts) => JSON.parse(await (await blob(url, opts)).text()),
    slot,
    /** What is in flight now: [{label, ageS, kB}], how many wait, and the counters. */
    snapshot() {
      const t = now();
      return {
        active: [...active].map((j) => ({ label: j.label, ageS: +((t - j.t0) / 1000).toFixed(1), kB: Math.round(j.bytes / 1024) })),
        queued: queue.filter((q) => !q.job.cancelled).length,
        ...stats,
      };
    },
    get activeCount() { return active.size; },
    stats,
  };
}
