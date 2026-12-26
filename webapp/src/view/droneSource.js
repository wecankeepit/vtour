// The drone film through Media Source Extensions (2026-11-12). The film used to be a progressive
// <video src> on the storage host, and Chrome's media loader keeps several range responses of it
// open and unread; over the host's one HTTP/2 connection three unread responses fill the flow-control
// window and every other request to the host hangs until the page is torn down (the manager's proof;
// detaching src does not release them). So no <video> ever points at a storage URL: the film comes in
// whole segments (manifest drone.segments: fmp4, about 4 s each, each starting on a keyframe), each
// fetched completely through the fetcher (abortable, timed out, capped), appended to a SourceBuffer:
//   - kept AHEAD_S ahead of the film time wanted, at most MAX_INFLIGHT segments loading at once;
//   - what is more than BEHIND_S behind (or far ahead, after a jump back) is removed;
//   - a jump aborts the segment fetches no longer wanted, and loads from the new place;
//   - pause() aborts every segment fetch (the host looks stuck), resume() carries on.
// ManagedMediaSource (iPhone Safari) where MediaSource is missing; neither: createDroneSource is null.

export const AHEAD_S = 25;
export const BEHIND_S = 30;
export const MAX_INFLIGHT = 2;

/** The segment holding film time t (starts ascending), clamped to the film. */
export function segAt(starts, t) {
  let lo = 0;
  let hi = starts.length - 1;
  if (t <= starts[0]) return 0;
  while (lo < hi) {
    const m = (lo + hi + 1) >> 1;
    if (starts[m] <= t) lo = m;
    else hi = m - 1;
  }
  return lo;
}

/** The segments to hold for film time t: from the one at t through the one at t + ahead. */
export function wantedSegs(starts, t, ahead = AHEAD_S) {
  const a = segAt(starts, t);
  const b = segAt(starts, t + ahead);
  const out = [];
  for (let i = a; i <= b; i += 1) out.push(i);
  return out;
}

export function mediaSourceClass(win = globalThis) {
  return win.MediaSource || win.ManagedMediaSource || null;
}

/**
 * video: the <video>; segs: manifest drone.segments; fileUrl(path) -> Promise<url>; fetchBuf(url,
 * {signal, priority, label}) -> Promise<ArrayBuffer>. Returns null when this browser has no MSE.
 */
export function createDroneSource(video, segs, { fileUrl, fetchBuf, MS = mediaSourceClass() } = {}) {
  if (!MS || !segs?.files?.length || !segs.starts?.length) return null;
  if (MS.isTypeSupported && !MS.isTypeSupported(segs.mime)) return null;
  const ms = new MS();
  const managed = typeof globalThis.ManagedMediaSource !== 'undefined' && MS === globalThis.ManagedMediaSource;
  if (managed) video.disableRemotePlayback = true;
  const objUrl = URL.createObjectURL(ms);
  video.src = objUrl; // a blob: URL: the element never talks to the storage host
  const n = segs.files.length;
  const end = (i) => (i + 1 < n ? segs.starts[i + 1] : segs.durationS);
  let sb = null;
  let initDone = false;
  let paused = false;
  const appended = new Set(); // segment indices in the buffer
  const inflight = new Map(); // index -> AbortController
  const ready = []; // [{i, buf}] waiting for the SourceBuffer
  let wantT = 0;
  let removing = null;
  const stats = { segLoads: 0, segAborted: 0, segErrors: 0, appends: 0, removes: 0, quota: 0 };

  const open = new Promise((resolve) => ms.addEventListener('sourceopen', resolve, { once: true }));
  open.then(async () => {
    try {
      ms.duration = segs.durationS;
    } catch { /* set later */ }
    sb = ms.addSourceBuffer(segs.mime);
    sb.mode = 'segments';
    sb.addEventListener('updateend', feed);
    sb.addEventListener('error', () => { stats.segErrors += 1; });
    loadInit();
  });

  function loadInit() {
    const ctl = new AbortController();
    inflight.set('init', ctl);
    fileUrl(segs.init).then((u) => fetchBuf(u, { signal: ctl.signal, priority: 0.5, label: 'drone init' })).then((buf) => {
      inflight.delete('init');
      ready.unshift({ i: 'init', buf });
      feed();
    }, (e) => {
      inflight.delete('init');
      if (e?.name !== 'AbortError') stats.segErrors += 1;
      setTimeout(() => { if (!initDone && !inflight.has('init') && !paused) loadInit(); }, 3000);
    });
  }

  /** Append what is ready, else remove what is no longer wanted; one SourceBuffer op at a time. */
  function feed() {
    if (!sb || sb.updating || ms.readyState === 'closed') return; // ('ended' reopens on the next append)
    if (removing) {
      for (const i of removing.drop) appended.delete(i);
      removing = null;
    }
    const k = ready.findIndex((r) => r.i === 'init');
    const next = k >= 0 ? ready.splice(k, 1)[0] : initDone ? ready.shift() : null;
    if (next) {
      try {
        sb.appendBuffer(next.buf);
        stats.appends += 1;
        if (next.i === 'init') initDone = true;
        else appended.add(next.i);
      } catch (e) {
        if (e?.name === 'QuotaExceededError') {
          stats.quota += 1;
          ready.unshift(next);
          trim(BEHIND_S / 3);
        } else stats.segErrors += 1;
      }
      return;
    }
    trim(BEHIND_S);
    if (initDone && appended.has(n - 1) && !inflight.size && !ready.length && ms.readyState === 'open' && !removing) {
      try { ms.endOfStream(); } catch { /* not yet */ }
    }
  }

  /** Remove segments wholly more than `behind` behind wantT, or beyond the window ahead. */
  function trim(behind) {
    if (!sb || sb.updating || ms.readyState === 'closed') return; // ('ended' reopens on the next append)
    // Never the segment an element waiting on a frame (a seek under way) waits on.
    const waiting = video.readyState < 2 && Number.isFinite(video.currentTime);
    const lo = (waiting ? Math.min(wantT, video.currentTime) : wantT) - behind;
    const hi = wantT + AHEAD_S + 8;
    const drop = [...appended].filter((i) => end(i) < lo || segs.starts[i] > hi);
    if (!drop.length) return;
    const a = Math.min(...drop.map((i) => segs.starts[i]));
    const b = Math.max(...drop.map(end));
    // One contiguous removal at a time: behind first.
    const behindDrop = drop.filter((i) => end(i) < lo);
    const [ra, rb, d] = behindDrop.length ? [0, Math.max(...behindDrop.map(end)), behindDrop] : [a, b, drop];
    try {
      sb.remove(Math.max(0, ra), rb);
      removing = { drop: d };
      stats.removes += 1;
    } catch { /* next time */ }
  }

  return {
    stats,
    get mediaSource() { return ms; },
    /** Keep the window around film time t loaded (call often; cheap when nothing changes). */
    update(t) {
      wantT = Math.max(0, Math.min(segs.durationS, t));
      if (paused) return;
      const want = wantedSegs(segs.starts, wantT);
      // The element waiting on a frame (a seek under way) waits on the segment at its own time: keep
      // that one wanted too, or a jump back's seek can wait forever once the tour rides on past it.
      const cur = video.currentTime;
      if (video.readyState < 2 && Number.isFinite(cur) && cur >= 0) {
        const k = segAt(segs.starts, Math.min(cur, segs.durationS));
        if (!want.includes(k)) want.unshift(k);
      }
      const wantSet = new Set(want);
      // A jump: fetches for segments no longer wanted are aborted (their bytes are not needed).
      for (const [i, ctl] of inflight) {
        if (i !== 'init' && !wantSet.has(i)) {
          ctl.abort();
          inflight.delete(i);
          stats.segAborted += 1;
        }
      }
      for (let r = ready.length - 1; r >= 0; r -= 1) if (ready[r].i !== 'init' && !wantSet.has(ready[r].i)) ready.splice(r, 1);
      for (const i of want) {
        if ([...inflight.keys()].filter((x) => x !== 'init').length >= MAX_INFLIGHT) break;
        if (appended.has(i) || inflight.has(i) || ready.some((r) => r.i === i)) continue;
        const ctl = new AbortController();
        inflight.set(i, ctl);
        stats.segLoads += 1;
        const nearness = i - want[0];
        fileUrl(segs.files[i]).then((u) => fetchBuf(u, { signal: ctl.signal, priority: 2.5 + nearness * 0.1, label: `drone seg ${i}` })).then((buf) => {
          if (inflight.get(i) !== ctl) return;
          inflight.delete(i);
          ready.push({ i, buf });
          ready.sort((x, y) => (x.i === 'init' ? -1 : y.i === 'init' ? 1 : x.i - y.i));
          feed();
        }, (e) => {
          if (inflight.get(i) === ctl) inflight.delete(i);
          if (e?.name !== 'AbortError') stats.segErrors += 1;
        });
      }
      feed();
    },
    /** The host looks stuck: abort every segment fetch (that releases the connection) and wait. */
    pause() {
      paused = true;
      for (const [, ctl] of inflight) ctl.abort();
      stats.segAborted += inflight.size;
      inflight.clear();
    },
    resume() {
      paused = false;
      if (!initDone && !inflight.has('init')) loadInit();
    },
    get paused() { return paused; },
    snapshot: () => ({ ...stats, inflight: [...inflight.keys()], appended: appended.size, ready: ready.length, paused, initDone,
      open: ms.readyState, aheadS: (() => {
        const b = video.buffered;
        for (let r = 0; r < b.length; r += 1) if (video.currentTime >= b.start(r) - 0.1 && video.currentTime <= b.end(r)) return +(b.end(r) - video.currentTime).toFixed(1);
        return 0;
      })() }),
    destroy() {
      this.pause();
      URL.revokeObjectURL(objUrl);
    },
  };
}
