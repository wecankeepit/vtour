// The in-between clips: a few reused <video> elements (iOS limits how many may live). sync() is told
// which clip URLs are wanted, nearest first (tour/preload.js preloadPlan); it keeps the elements that
// hold one, loads the missing ones into elements holding nothing wanted, and stops a superseded load at
// once (its element is freed: a load the rider has passed never blocks later ones). drive() shows a
// clip only when its element can play it, never loading on its own; the caller shows a pano otherwise.
// With fetchBlob (src/net/fetcher.js) a clip's bytes are fetched first, abortably and with timeouts,
// into a blob URL the element plays from: no element ever holds a connection to the storage host (a
// <video> loading over the network can keep one open, and the browser has 6 to that host). Freeing a
// slot aborts its fetch and revokes its blob URL.
// A load that errors, or stalls past STALL_MS without a frame, is retried after a growing backoff; so
// is an element that has lost its frame (readyState under 2: after a seek, or its data dropped) while
// the browser has stopped fetching for it (networkState idle) for IDLE_MS: left alone it never comes
// back, and its step would never show its clip again (the Walk freeze of 2026-11-11).

const RATE = [0.0625, 16];
const DRIFT_S = 0.12;
export const STALL_MS = 8000;
const clipLabel = (url) => `clip ${(/steps(?:%2F|\/)(\d+r?)\.mp4/i.exec(url) || [])[1] || '?'}`;
export const IDLE_MS = 1500;
export const backoffMs = (tries) => Math.min(30000, 1000 * 2 ** Math.max(0, tries - 1));

export function createClipPlayer(els, { now = () => performance.now(), fetchBlob = null } = {}) {
  const slots = els.map((el) => ({ el, url: null, t0: 0, ready: false, lowSince: null, ctl: null, blobUrl: null, fetching: false }));
  let shown = null; // slot
  const failed = new Map(); // url -> {tries, retryAt}
  const stats = { loads: 0, errors: 0, stalls: 0, idle: 0, aborted: 0, fetchErrors: 0, loadS: 1, lastLoadS: null };

  for (const sl of slots) {
    const { el } = sl;
    el.addEventListener('loadeddata', () => {
      if (!sl.url || sl.ready) return;
      sl.ready = true;
      const s = (now() - (sl.fetchT0 ?? sl.t0)) / 1000; // from the fetch's start: what a load really takes
      stats.lastLoadS = s;
      stats.loadS += (s - stats.loadS) * 0.3; // the load time the preloader plans with
      failed.delete(sl.url);
    });
    el.addEventListener('error', () => {
      if (!sl.url || !el.getAttribute('src')) return;
      stats.errors += 1;
      fail(sl);
    });
  }

  function fail(sl) {
    const f = failed.get(sl.url) || { tries: 0, retryAt: 0 };
    f.tries += 1;
    f.retryAt = now() + backoffMs(f.tries);
    failed.set(sl.url, f);
    free(sl);
  }
  function free(sl) {
    if (shown === sl) {
      sl.el.classList.remove('on');
      shown = null;
    }
    sl.url = null;
    sl.ready = false;
    sl.lowSince = null;
    if (sl.fetching) {
      // Passed (or failed) before its bytes were in: it took at least this long, and the planner
      // should know (a load that never finishes would never teach it that clips are slow here).
      const took = (now() - sl.fetchT0) / 1000;
      if (took * 1.5 > stats.loadS) stats.loadS += (took * 1.5 - stats.loadS) * 0.3;
    }
    sl.ctl?.abort();
    sl.ctl = null;
    sl.fetching = false;
    if (!sl.el.paused) sl.el.pause();
    sl.el.removeAttribute('src');
    sl.el.removeAttribute('data-url');
    sl.el.load(); // drops the old load's connection
    if (sl.blobUrl) URL.revokeObjectURL(sl.blobUrl);
    sl.blobUrl = null;
  }
  function load(sl, url) {
    stats.loads += 1;
    sl.url = url;
    sl.ready = false;
    sl.lowSince = null;
    sl.t0 = now();
    sl.fetchT0 = sl.t0;
    sl.el.dataset.url = url;
    if (!fetchBlob) {
      sl.el.src = url;
      sl.el.load();
      return;
    }
    const ctl = new AbortController();
    sl.ctl = ctl;
    sl.fetching = true;
    fetchBlob(url, { signal: ctl.signal, priority: 2, label: clipLabel(url) }).then((blob) => {
      if (sl.ctl !== ctl) return; // freed meanwhile
      sl.fetching = false;
      sl.blobUrl = URL.createObjectURL(blob);
      sl.t0 = now(); // the element's own load starts now (from memory)
      sl.el.src = sl.blobUrl;
      sl.el.load();
    }, (e) => {
      if (sl.ctl !== ctl || e?.name === 'AbortError') return;
      stats.fetchErrors += 1;
      fail(sl);
    });
  }
  const find = (url) => slots.find((sl) => sl.url === url) || null;
  const canTry = (url) => !failed.has(url) || now() >= failed.get(url).retryAt;

  return {
    /** Keep these clip URLs loaded or loading (nearest first); free the rest (not the one shown). load:
     * false keeps what is held but starts nothing new (something more urgent is loading). */
    sync(urls, { load: allowLoad = true } = {}) {
      const want = [...new Set(urls.filter(Boolean))];
      for (const sl of slots) {
        if (!sl.url) continue;
        if (sl.el.readyState >= 2 || sl.fetching) {
          sl.lowSince = null; // (a fetch in flight has its own timeouts: src/net/fetcher.js)
          continue;
        }
        if (sl.lowSince == null) sl.lowSince = now();
        // A stalled load, or a frame lost with nothing being fetched: drop it and load it again.
        const idle = sl.el.networkState === 1 && now() - sl.lowSince > IDLE_MS;
        if ((!sl.ready && now() - sl.t0 > STALL_MS) || idle) {
          if (idle) stats.idle += 1;
          else stats.stalls += 1;
          fail(sl);
        }
      }
      for (const sl of slots) {
        if (sl.url && sl !== shown && !want.includes(sl.url)) {
          if (!sl.ready) stats.aborted += 1;
          free(sl);
        }
      }
      for (const u of allowLoad ? want : []) {
        if (find(u) || !canTry(u)) continue;
        const sl = slots.find((x) => !x.url && x !== shown);
        if (!sl) break;
        load(sl, u);
      }
    },
    /** Whether an element holds `url` (loaded or loading). */
    has: (url) => !!find(url),
    /** Whether `url` can be shown now (loaded far enough to draw a frame). */
    ready: (url) => !!find(url)?.ready && find(url).el.readyState >= 2,
    /**
     * Show clip `url` at `time` s: rate > 0 playing at that speed, 0 holding the frame. Returns false
     * (and shows nothing) when it is not ready: the caller shows a pano.
     */
    drive(url, time, rate) {
      const sl = find(url);
      if (!sl || !sl.ready || sl.el.readyState < 2) return false;
      const { el } = sl;
      const dur = el.duration || 5;
      const t = Math.max(0, Math.min(dur - 0.01, time));
      if (rate > 0) {
        el.playbackRate = Math.max(RATE[0], Math.min(RATE[1], rate));
        if (el.paused && !el.ended) el.play().catch(() => {});
        if (Math.abs(el.currentTime - t) > DRIFT_S && !el.seeking) el.currentTime = t;
      } else {
        if (!el.paused) el.pause();
        if (Math.abs(el.currentTime - t) > 0.02 && !el.seeking) el.currentTime = t;
      }
      if (shown !== sl) {
        if (shown) {
          shown.el.classList.remove('on');
          if (!shown.el.paused) shown.el.pause();
        }
        el.classList.add('on');
        shown = sl;
      }
      return true;
    },
    hide() {
      if (shown) {
        shown.el.classList.remove('on');
        if (!shown.el.paused) shown.el.pause();
        shown = null;
      }
    },
    isShowing: () => shown != null,
    shownUrl: () => shown?.url || null,
    state: () => slots.map((sl) => ({ url: sl.url, ready: sl.ready, rs: sl.el.readyState, fetching: sl.fetching, shown: sl === shown })),
    failed,
    stats,
  };
}
