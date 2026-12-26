// The look-around viewer: an equirect panorama on the inside of a sphere (three.js), at a compass yaw,
// pitch and horizontal field of view. Textures are cached by key (a pano and its size: full, or the
// small one that carries a ride), loaded at most MAX_LOADS at a time in the order want() gives them,
// retried with backoff when a load fails. A load no longer wanted is aborted at once (fetch with an
// AbortController), so panos already passed never hold the slots the ones ahead need. A change of
// pano crossfades from the last one over FADE_MS.

import * as THREE from 'three';

export const KEEP = { hi: 6, lo: 32 };
export const MAX_LOADS = 4;
export const FADE_MS = 250;
const rad = (d) => (d * Math.PI) / 180;

/**
 * Which cached textures of one size to evict ([key, entry] pairs, entry {size, used, loading}): beyond max,
 * the least recently used, never one wanted now (keep), loading, or on a sphere now (inUse: the one shown,
 * and the one a crossfade fades from). Disposing a texture still on a sphere made three.js upload it again
 * on the next draw, a GPU copy nothing ever freed (the LA memory growth, 2026-11-24).
 */
export function evictKeys(entries, { size, max, keep = new Set(), inUse = new Set() }) {
  const mine = entries.filter(([, e]) => e.size === size);
  if (mine.length <= max) return [];
  return mine.filter(([k, e]) => !keep.has(k) && !inUse.has(k) && !e.loading)
    .sort((a, b) => a[1].used - b[1].used).slice(0, mine.length - max).map(([k]) => k);
}
const backoffMs = (tries) => Math.min(30000, 1000 * 2 ** Math.max(0, tries - 1));

export function createPanoView(canvas, { fetchBlob = null } = {}) {
  let fadeMs = FADE_MS; // setFadeMs: shorter at speed, so 3 panoramas a second are not mostly crossfade
  let lastLook = null; // the look the last show() drew (renderSide turns from it)
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, 16 / 9, 0.1, 100);
  const sphere = (r) => {
    const g = new THREE.SphereGeometry(r, 128, 64);
    g.scale(-1, 1, 1);
    return g;
  };
  // The back sphere holds the pano being faded from; the front one the pano shown, fading in.
  const backMat = new THREE.MeshBasicMaterial({ color: 0x111111 });
  const frontMat = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0, depthWrite: false });
  const back = new THREE.Mesh(sphere(10), backMat);
  const front = new THREE.Mesh(sphere(9.9), frontMat);
  front.visible = false;
  scene.add(back, front);
  const cache = new Map(); // key -> {tex, ready, used, loading, size, ctl, blobUrl}
  const failed = new Map(); // key -> {tries, retryAt}
  let inflight = 0;
  let shown = null; // key drawn
  let fade = null; // {t0}
  let aspect = 16 / 9;
  const stats = { loads: 0, errors: 0, aborted: 0 };

  function release(e) {
    e.tex?.dispose();
    if (e.blobUrl) URL.revokeObjectURL(e.blobUrl);
    e.tex = null;
    e.blobUrl = null;
  }

  function start(key, url, size) {
    const ctl = new AbortController();
    const e = { tex: null, ready: false, used: performance.now(), loading: true, size, ctl, blobUrl: null };
    cache.set(key, e);
    inflight += 1;
    stats.loads += 1;
    let done = false;
    const finish = () => {
      if (!done) inflight -= 1;
      done = true;
      e.loading = false;
      e.ctl = null;
    };
    const priority = size === 'lo' ? 1 : 3;
    (fetchBlob ? fetchBlob(url, { signal: ctl.signal, priority, label: `pano ${key}` })
      : fetch(url, { signal: ctl.signal, mode: 'cors', credentials: 'omit' }).then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.blob();
      }))
      .then((blob) => {
        e.blobUrl = URL.createObjectURL(blob);
        const img = new Image();
        img.src = e.blobUrl;
        return img.decode().then(() => img);
      })
      .then((img) => {
        finish();
        if (cache.get(key) !== e) {
          release(e); // evicted meanwhile
          return;
        }
        const tex = new THREE.Texture(img);
        tex.colorSpace = THREE.SRGBColorSpace;
        tex.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
        tex.generateMipmaps = true;
        tex.needsUpdate = true;
        e.tex = tex;
        e.ready = true;
        failed.delete(key);
      })
      .catch((err) => {
        finish();
        release(e);
        if (cache.get(key) === e) cache.delete(key);
        if (err?.name === 'AbortError') {
          stats.aborted += 1;
          return;
        }
        stats.errors += 1;
        const f = failed.get(key) || { tries: 0, retryAt: 0 };
        f.tries += 1;
        f.retryAt = performance.now() + backoffMs(f.tries);
        failed.set(key, f);
      });
  }

  function evict(size, keep) {
    const inUse = new Set();
    for (const [k, e] of cache) if (k === shown || (e.tex && (e.tex === frontMat.map || e.tex === backMat.map))) inUse.add(k);
    for (const k of evictKeys([...cache.entries()], { size, max: KEEP[size], keep, inUse })) {
      release(cache.get(k));
      cache.delete(k);
    }
  }

  // The equirect's centre column faces centerHeading; compass increases to the right.
  function drawAt(yaw, pitch, hfov, centerHeading) {
    const a = rad(yaw - centerHeading);
    const p = rad(pitch);
    camera.fov = (2 * Math.atan(Math.tan(rad(hfov) / 2) / aspect) * 180) / Math.PI;
    camera.updateProjectionMatrix();
    camera.lookAt(-Math.cos(a) * Math.cos(p), Math.sin(p), -Math.sin(a) * Math.cos(p));
    renderer.render(scene, camera);
  }

  return {
    /**
     * Load these ({key, url, size: 'hi'|'lo'}), most wanted first: at most MAX_LOADS at a time, a key
     * that failed only after its backoff. Textures not wanted are evicted beyond KEEP.
     */
    want(list) {
      const keep = new Set(list.map((x) => x.key));
      const t = performance.now();
      // Loads no longer wanted (passed, or beyond the window now): aborted, their slots freed.
      for (const [k, e] of cache) if (e.loading && e.ctl && !keep.has(k)) e.ctl.abort();
      for (const x of list) {
        const e = cache.get(x.key);
        if (e) {
          e.used = t;
          continue;
        }
        if (inflight >= MAX_LOADS) continue;
        const f = failed.get(x.key);
        if (f && t < f.retryAt) continue;
        if (x.url) start(x.key, x.url, x.size);
      }
      evict('hi', keep);
      evict('lo', keep);
    },
    ready: (key) => !!cache.get(key)?.ready,
    resize(w, h) {
      renderer.setSize(w, h, false);
      aspect = w / h;
      camera.aspect = aspect;
    },
    /** Draw texture `key` (ready) looking at compass yaw, pitch (up +) with horizontal fov hfov. */
    show(key, yaw, pitch, hfov, centerHeading = 0) {
      const e = cache.get(key);
      const now = performance.now();
      if (e?.ready) {
        e.used = now;
        if (frontMat.map !== e.tex) {
          // Crossfade: what was in front goes to the back, the new one fades in over it.
          if (frontMat.map && front.visible) {
            backMat.map = frontMat.map;
            backMat.color.set(0xffffff);
            backMat.needsUpdate = true;
          }
          frontMat.map = e.tex;
          frontMat.needsUpdate = true;
          front.visible = true;
          fade = backMat.map ? { t0: now } : null;
          frontMat.opacity = fade ? 0 : 1;
        }
        shown = key;
      }
      if (fade) {
        const f = Math.min(1, (now - fade.t0) / fadeMs);
        frontMat.opacity = f;
        if (f >= 1) {
          fade = null;
          // The pano faded from is no longer drawn: off the back sphere, so its texture can be let go.
          backMat.map = null;
          backMat.color.set(0x111111);
          backMat.needsUpdate = true;
        }
      }
      lastLook = { yaw, pitch, hfov, centerHeading };
      drawAt(yaw, pitch, hfov, centerHeading);
      return shown === key;
    },
    /**
     * The panorama shown (as the last show() drew it, crossfade and all) seen dyaw degrees to the side,
     * copied into a 2D canvas the size of this one (the triptych's side screens: one texture, three views);
     * this canvas is drawn back to the centre view after. False before anything is shown.
     */
    renderSide(target, dyaw) {
      if (!lastLook || !front.visible || !canvas.width || !canvas.height) return false; // not laid out yet
      const { yaw, pitch, hfov, centerHeading } = lastLook;
      drawAt(yaw + dyaw, pitch, hfov, centerHeading);
      const ctx = target.getContext('2d');
      if (target.width !== canvas.width || target.height !== canvas.height) {
        target.width = canvas.width;
        target.height = canvas.height;
      }
      ctx.drawImage(canvas, 0, 0);
      drawAt(yaw, pitch, hfov, centerHeading);
      return true;
    },
    shownKey: () => shown,
    /** The crossfade's length for the panoramas shown next (FADE_MS by default). */
    setFadeMs(ms) {
      fadeMs = Math.max(0, +ms || 0);
    },
    inflight: () => inflight,
    failed,
    stats,
  };
}
