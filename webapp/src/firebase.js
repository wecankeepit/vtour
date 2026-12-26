// Sign-in and where tour files come from. The hosted app requires Google sign-in as the owner; the
// files then come from Firebase Storage (tours/<slug>/...), which only the owner can read
// (storage.rules). Under `vite dev` (unless ?remote) the app skips sign-in
// and reads the local package that engine/webexport.py wrote (served at /tour-data/<slug>/).

import { firebaseConfig, OWNER_EMAIL, DEMO } from './config.js';

let fb = null;

/** The Firebase app, auth and storage (loaded once, on first use). */
export async function firebase() {
  if (fb) return fb;
  const [{ initializeApp }, auth, storage] = await Promise.all([
    import('firebase/app'),
    import('firebase/auth'),
    import('firebase/storage'),
  ]);
  const app = initializeApp(firebaseConfig);
  fb = { app, auth, storage, authInst: auth.getAuth(app), storageInst: storage.getStorage(app) };
  return fb;
}

// vite dev reads the local package without sign-in unless ?remote, and so does the public example (config.js DEMO), whose
// tours stand beside the page; every other build signs in.
export const localMode = () => DEMO || (import.meta.env.DEV && !new URLSearchParams(location.search).has('remote'));

/** Resolves to the signed-in owner (or a local stand-in); shows the sign-in screen until then. */
export async function signedIn({ onSignInScreen }) {
  if (localMode()) return { email: 'local dev', local: true };
  if (!firebaseConfig.apiKey) throw new Error('No Firebase config in this build (src/config.js).');
  const { auth, authInst } = await firebase();
  return new Promise((resolve) => {
    auth.onAuthStateChanged(authInst, (user) => {
      if (user && user.email === OWNER_EMAIL && user.emailVerified) resolve(user);
      else onSignInScreen(user ? `${user.email} is not allowed here.` : '');
    });
  });
}

// Popup sign-in from the tap; where the browser blocks popups or cannot open one (some tablets, a
// home-screen web app), a redirect instead. onAuthStateChanged picks up the redirect's result when
// the page comes back.
export const REDIRECT_CODES = new Set(['auth/popup-blocked', 'auth/operation-not-supported-in-this-environment',
  'auth/cancelled-popup-request']);

export function signInWithGoogle() {
  // Firebase is loaded by the time the sign-in screen shows (signedIn), so the popup opens in the
  // tap itself: iOS Safari blocks a popup opened after an await.
  const go = ({ auth, authInst }) => {
    const provider = new auth.GoogleAuthProvider();
    provider.setCustomParameters({ prompt: 'select_account', login_hint: OWNER_EMAIL });
    return auth.signInWithPopup(authInst, provider).catch((e) => {
      if (!REDIRECT_CODES.has(e?.code)) throw e;
      return auth.signInWithRedirect(authInst, provider);
    });
  };
  return fb ? go(fb) : firebase().then(go);
}

export async function signOutNow() {
  if (localMode()) return;
  const { auth, authInst } = await firebase();
  await auth.signOut(authInst);
}

/**
 * A tour's file source: url(path) -> a URL the browser can load (range requests for video). With a
 * fetcher (src/net/fetcher.js), Storage's getDownloadURL runs in one of its slots with a deadline,
 * so these lookups count against the connections to the storage host and never hang a caller.
 */
export async function tourSource(slug, net = null) {
  if (localMode()) {
    const base = `/tour-data/${slug}/`;
    // Dev only: ?urldelay=<ms> and ?urlfail=<0..1> stand in for getDownloadURL's latency and its
    // occasional failure (the hosted app resolves every file through Storage), for the ride checks.
    const q = new URLSearchParams(location.search);
    const delay = +(q.get('urldelay') || 0);
    const failP = +(q.get('urlfail') || 0);
    return {
      local: true,
      async url(p) {
        if (delay) await new Promise((r) => setTimeout(r, delay * (0.5 + Math.random())));
        if (failP && Math.random() < failP) throw Object.assign(new Error(`simulated getDownloadURL failure: ${p}`), { code: 'storage/simulated' });
        return base + p;
      },
    };
  }
  const { storage, storageInst } = await firebase();
  storageInst.maxOperationRetryTime = 15000; // the SDK gives up on a lookup after 15 s (2 min by default)
  const cache = new Map();
  return {
    local: false,
    async url(p) {
      if (!cache.has(p)) {
        // A failed lookup is not kept: the next ask tries again (the caller backs off).
        const get = () => storage.getDownloadURL(storage.ref(storageInst, `tours/${slug}/${p}`));
        const pr = net ? net.slot(get, { priority: 0, label: `url ${p}`, deadlineMs: 15000 }) : get();
        cache.set(p, pr);
        pr.catch(() => { if (cache.get(p) === pr) cache.delete(p); });
      }
      return cache.get(p);
    },
  };
}

/**
 * The seeding dry run's files (the seedlab review page): url(path) for seedlab/<path> in the private bucket
 * (the owner's sign-in, storage.rules unchanged; engine/seedlab_upload.py puts them there), or under vite
 * dev the local /seed-data/ (vite.config.js: data/seed-dryrun via VTOUR_SEED, else the dev fixtures).
 * Not cached: a new run is uploaded over the old one, and the page reloads it on a case switch.
 */
export async function seedSource(net = null) {
  if (localMode()) return { local: true, url: async (p) => `/seed-data/${p}` };
  const { storage, storageInst } = await firebase();
  storageInst.maxOperationRetryTime = 15000;
  return {
    local: false,
    url(p) {
      const get = () => storage.getDownloadURL(storage.ref(storageInst, `seedlab/${p}`));
      return net ? net.slot(get, { priority: 0, label: `url seedlab/${p}`, deadlineMs: 15000 }) : get();
    },
  };
}
