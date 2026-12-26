// Where the library, the runner's heartbeat and tour requests live. The hosted app: Firestore
// (tours/, runners/pc, tourRequests/; firestore.rules lets the owner write only tourRequests). Under
// vite dev: an in-memory store with the two library tours, and with ?mockRunner=1 a stand-in for the
// PC's runner (src/gen/mockRunner.js, never part of a production build).

import { firebase, localMode } from '../firebase.js';
import { DEFAULT_TOUR, DEMO } from '../config.js';
import { resolveServerTime } from './plan.js';

/** Mount Vernon is in the library even before its tours/ document exists. */
export const BUILTIN_TOURS = DEMO ? [] : [{
  slug: DEFAULT_TOUR, title: 'Mount Vernon Place to Inner Harbor', lengthM: 1556, stops: 5, hasClips: true, hasDrone: true,
  from: { text: 'Mount Vernon Place, Baltimore' }, to: { text: 'Inner Harbor, Baltimore' }, builtin: true,
  thumb: `tours/${DEFAULT_TOUR}/thumb.jpg`, // the first stop's view, as tourgen makes them (shown once uploaded)
}];

/**
 * The library: the tours/ documents plus the built-in ones they do not cover, newest first. A
 * document wins, and what it lacks (Mount Vernon's has no thumb) comes from the built-in entry.
 */
export function libraryList(docs) {
  const bySlug = new Map();
  for (const d of docs || []) if (d && typeof d.slug === 'string' && d.slug) bySlug.set(d.slug, d);
  for (const b of BUILTIN_TOURS) {
    const d = bySlug.get(b.slug);
    if (!d) bySlug.set(b.slug, b);
    else for (const [k, v] of Object.entries(b)) if (d[k] == null && k !== 'builtin') bySlug.set(b.slug, { ...bySlug.get(b.slug), [k]: v });
  }
  return [...bySlug.values()].sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')));
}

/** Set a dotted field path ("approvals.clipsUsd") in a plain object (the memory store's updateDoc). */
export function setPath(obj, path, value) {
  const parts = path.split('.');
  let o = obj;
  for (const k of parts.slice(0, -1)) {
    if (!o[k] || typeof o[k] !== 'object') o[k] = {};
    o = o[k];
  }
  o[parts[parts.length - 1]] = value;
}

const clone = (x) => (x == null ? x : JSON.parse(JSON.stringify(x)));

/** The dev store: collections in memory (kept in sessionStorage across reloads), with listeners. */
export function createMemoryStore(seed = {}, { persist = true } = {}) {
  const KEY = 'vtour.devstore.v1';
  let data = { tours: {}, runners: {}, tourRequests: {}, ...clone(seed) };
  if (persist) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(KEY) || 'null');
      if (saved) data = { ...data, tourRequests: saved.tourRequests || {}, tours: { ...data.tours, ...(saved.tours || {}) } };
    } catch { /* none */ }
  }
  const subs = new Set(); // {col, id, cb}
  const save = () => {
    if (!persist) return;
    try { sessionStorage.setItem(KEY, JSON.stringify({ tourRequests: data.tourRequests, tours: data.tours })); } catch { /* full */ }
  };
  const emit = (col, id) => {
    for (const s of subs) {
      if (s.col !== col) continue;
      if (s.id == null) s.cb(Object.entries(data[col]).map(([k, v]) => ({ id: k, ...clone(v) })));
      else if (s.id === id) s.cb(data[col][id] ? { id, ...clone(data[col][id]) } : null);
    }
  };
  const watch = (col, id, cb) => {
    const s = { col, id, cb };
    subs.add(s);
    queueMicrotask(() => (id == null ? emit(col, null) : s.cb(data[col][id] ? { id, ...clone(data[col][id]) } : null)));
    return () => subs.delete(s);
  };
  let n = 0;
  return {
    kind: 'memory',
    watchTours: (cb) => watch('tours', null, cb),
    watchRunner: (cb) => watch('runners', 'pc', cb),
    watchRequest: (id, cb) => watch('tourRequests', id, cb),
    async createRequest(doc) {
      n += 1;
      const id = `dev${Date.now().toString(36)}${n}`;
      data.tourRequests[id] = clone(doc);
      save();
      emit('tourRequests', id);
      return id;
    },
    async updateRequest(id, patch) {
      const d = data.tourRequests[id];
      if (!d) throw new Error(`No request ${id}`);
      for (const [k, v] of Object.entries(clone(resolveServerTime(patch, new Date().toISOString())))) setPath(d, k, v);
      save();
      emit('tourRequests', id);
    },
    async thumbUrl(path) {
      return path ? `/tour-data/${String(path).replace(/^tours\//, '')}` : null;
    },
    // The mock runner's side (dev only): the PC's writes.
    _put(col, id, doc) {
      data[col][id] = clone(doc);
      if (col !== 'runners') save();
      emit(col, id);
      emit(col, null);
    },
    _get: (col, id) => clone(data[col][id]),
    _watchAll: (col, cb) => watch(col, null, cb),
  };
}

/** The hosted store: Firestore and Storage, signed in as the owner. */
export async function createFirestoreStore() {
  const [{ app, storage, storageInst }, fs] = await Promise.all([firebase(), import('firebase/firestore')]);
  const db = fs.getFirestore(app);
  const withId = (d) => (d.exists() ? { id: d.id, ...d.data() } : null);
  return {
    kind: 'firestore',
    watchTours: (cb) => fs.onSnapshot(fs.collection(db, 'tours'), (q) => cb(q.docs.map(withId)), (e) => { console.warn('[vtour] tours', e.code); cb([]); }),
    watchRunner: (cb) => fs.onSnapshot(fs.doc(db, 'runners', 'pc'), (d) => cb(withId(d)), (e) => { console.warn('[vtour] runner', e.code); cb(null); }),
    watchRequest: (id, cb) => fs.onSnapshot(fs.doc(db, 'tourRequests', id), (d) => cb(withId(d)), (e) => console.warn('[vtour] request', e.code)),
    async createRequest(doc) {
      const ref = await fs.addDoc(fs.collection(db, 'tourRequests'), doc);
      return ref.id;
    },
    updateRequest: (id, patch) => fs.updateDoc(fs.doc(db, 'tourRequests', id), resolveServerTime(patch, fs.serverTimestamp())),
    async thumbUrl(path) {
      return path ? storage.getDownloadURL(storage.ref(storageInst, path)) : null;
    },
  };
}

/**
 * Dev only (?devFirestore=1 under vite dev): the real Firestore through the dev server's proxy
 * (dev/firestore-proxy.mjs), polled, so the screen can be checked against the PC's runner headless.
 * New requests get ids worker1-test-<time>, the only ones the proxy lets it write.
 */
export function createDevFirestoreStore({ fetchJson = (u, o) => fetch(u, o).then((r) => r.json()), every = { request: 2000, runner: 5000, tours: 15000 } } = {}) {
  const poll = (url, ms, cb) => {
    let last = null;
    let stop = false;
    const tick = async () => {
      if (stop) return;
      try {
        const d = await fetchJson(url);
        const k = JSON.stringify(d);
        if (k !== last) {
          last = k;
          cb(d && !d.error ? d : (Array.isArray(d) ? d : null));
        }
      } catch { /* next time */ }
      if (!stop) setTimeout(tick, ms);
    };
    tick();
    return () => { stop = true; };
  };
  const post = async (op, id, body) => {
    const r = await fetchJson(`/dev-firestore/${op}/tourRequests/${encodeURIComponent(id)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r || r.error) throw new Error(r?.error || 'proxy error');
    return r;
  };
  return {
    kind: 'dev-firestore',
    watchTours: (cb) => poll('/dev-firestore/list/tours', every.tours, (l) => cb(Array.isArray(l) ? l : [])),
    watchRunner: (cb) => poll('/dev-firestore/doc/runners/pc', every.runner, cb),
    watchRequest: (id, cb) => poll(`/dev-firestore/doc/tourRequests/${encodeURIComponent(id)}`, every.request, cb),
    async createRequest(doc) {
      const id = `worker1-test-${Date.now().toString(36)}`;
      await post('create', id, doc);
      return id;
    },
    updateRequest: (id, patch) => post('update', id, resolveServerTime(patch, new Date().toISOString())),
    async thumbUrl(path) {
      // The real Storage download URL (the hosted app's form), so the library is checked as hosted.
      if (!path) return null;
      const r = await fetchJson(`/dev-firestore/storage-url?path=${encodeURIComponent(path)}`);
      return r?.url || null;
    },
  };
}

/** Seed for the dev store: the two library tours (Mount Vernon and Fell's Point, local packages). */
export const DEV_TOURS = {
  [DEFAULT_TOUR]: { ...BUILTIN_TOURS[0], builtin: undefined, createdAt: '2026-11-10T20:00:00Z' },
  'fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk': {
    slug: 'fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk', title: "Fell's Point to Patterson Park",
    createdAt: '2026-11-12T03:00:00Z', lengthM: 1756, stops: 3, hasClips: false, hasDrone: false,
    from: { text: "Fell's Point, Baltimore" }, to: { text: 'Patterson Park Pagoda, Baltimore' },
    thumb: 'tours/fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk/thumb.jpg',
  },
};

let storeP = null;
/** The store for this page (one). */
export function getStore() {
  if (!storeP) {
    storeP = (async () => {
      if (DEMO) {
        const tours = await fetch('/tour-data/index.json').then((r) => r.json());
        return createMemoryStore({ tours: Object.fromEntries(tours.map((t) => [t.slug, t])) }, { persist: false });
      }
      if (!localMode()) return createFirestoreStore();
      if (import.meta.env.DEV && new URLSearchParams(location.search).has('devFirestore')) return createDevFirestoreStore();
      const st = createMemoryStore({ tours: JSON.parse(JSON.stringify(DEV_TOURS)) });
      if (import.meta.env.DEV && new URLSearchParams(location.search).has('mockRunner')) {
        const { startMockRunner } = await import('./mockRunner.js');
        startMockRunner(st);
      }
      return st;
    })();
  }
  return storeP;
}
