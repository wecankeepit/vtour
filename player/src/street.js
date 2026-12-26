// Street-level renderer: MapillaryJS showing the Rail's indexed image for the
// controller's current s. Same controller as the air view; this module only
// renders. Lifecycle follows godseye's streetLevel/providers/mapillary/viewer.js
// (cover off, manual resize, creatorUsername for attribution).
import { TransitionMode, Viewer } from 'mapillary-js';
import 'mapillary-js/dist/mapillary.css';

import { angleDiffDeg, sampleAt } from './rail.js';

const MIN_REQUEST_MS = 450; // at most about two image transitions a second

export function sampleIndex(idx, s) {
  let lo = 0;
  let hi = idx.n - 1;
  if (s <= 0) return 0;
  if (s >= idx.s[hi]) return hi;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (idx.s[mid] <= s) lo = mid;
    else hi = mid;
  }
  return s - idx.s[lo] < idx.s[hi] - s ? lo : hi;
}

/** Metres from s to the next sample that has an image (Infinity if none). */
export function nextImageGap(idx, s) {
  for (let i = sampleIndex(idx, s); i < idx.n; i += 1) {
    if (idx.rail.samples[i].image) return Math.max(0, idx.s[i] - s);
  }
  return Infinity;
}

/** Basic image coordinates [x, y] that point a viewer at bearing/pitch. */
export function centerFor(image, bearingDeg, pitchOffsetDeg) {
  const diff = angleDiffDeg(image.compass, bearingDeg);
  if (image.pano) {
    const x = (((0.5 + diff / 360) % 1) + 1) % 1;
    return [x, Math.min(0.95, Math.max(0.05, 0.5 - pitchOffsetDeg / 180))];
  }
  // A flat photo is fitted to the view, so any pan shows its edge: look-around
  // is limited to the frame (PLAN.md), and the photo stays centred.
  return [0.5, 0.5];
}

/**
 * MapillaryJS (and Street View) build their WebGL renderers lazily and offer no
 * context options. Recording reads the canvas outside its render loop, so
 * WebGL contexts keep their drawing buffer once a host is registered.
 */
const preserveHosts = new Set();

export function preserveDrawingBufferIn(host) {
  preserveHosts.add(host);
  const proto = HTMLCanvasElement.prototype;
  if (proto.__journeyPatched) return;
  const orig = proto.getContext;
  proto.getContext = function getContext(type, attrs) {
    // Every WebGL context: Street View creates its canvas before attaching it to
    // the host, so a host check misses it. Cesium already asks for this.
    if (/webgl/.test(type)) attrs = { ...(attrs || {}), preserveDrawingBuffer: true };
    return orig.call(this, type, attrs);
  };
  proto.__journeyPatched = true;
}

export function createStreetPlayer({ host, token, idx }) {
  preserveDrawingBufferIn(host);
  const viewer = new Viewer({
    accessToken: token,
    container: host,
    component: {
      cover: false,
      attribution: true,
      bearing: true,
      keyboard: false, // the journey controller owns the keys
      pointer: false, // and the drag (gaze offsets)
      sequence: false,
      direction: false,
      zoom: false,
    },
    trackResize: false,
    // Off: periphery panning bulk-fetches neighbour images we never show.
    combinedPanning: false,
  });
  // The Rail index picks every image, so MapillaryJS's spatial neighbour graph
  // (bulk image_ids fetches with meshes, which Mapillary answered 500 on
  // 2026-10-14) is unused. Sequence mode (GraphMode.Sequence = 0) skips it.
  // Private API: if a later MapillaryJS moves it, only the prefetch returns.
  try {
    viewer._navigator?.graphService?.setGraphMode?.(0);
  } catch {
    /* internal API changed */
  }
  const st = {
    shownId: null,
    shown: null, // {id, sequence, pano, compass, capturedAt, creator}
    loading: null,
    lastRequest: 0,
    lastSequence: null,
    transitions: 0,
    cuts: 0,
    errors: [],
    gap: false,
  };

  function request(img, now) {
    st.lastRequest = now;
    const cut = st.lastSequence != null && img.sequence !== st.lastSequence;
    viewer.setTransitionMode(cut ? TransitionMode.Instantaneous : TransitionMode.Default);
    st.loading = img.id;
    viewer
      .moveTo(img.id)
      .then((image) => {
        st.shownId = img.id;
        st.shown = {
          ...img,
          compass: Number.isFinite(image.computedCompassAngle) ? image.computedCompassAngle : img.compass,
          creator: image.creatorUsername || img.creator || null,
          capturedAt: image.capturedAt ?? img.capturedAt,
        };
        st.lastSequence = img.sequence;
        st.transitions += 1;
        if (cut) st.cuts += 1;
      })
      .catch((e) => {
        // A newer moveTo aborts the older one; that is not an error.
        if (!/abort/i.test(`${e?.name} ${e?.message}`)) {
          st.errors.push(`${e?.name}: ${e?.message}`);
          console.error('Mapillary moveTo failed', img.id, e?.message);
        }
      })
      .finally(() => {
        if (st.loading === img.id) st.loading = null;
      });
  }

  /** Called on a timer while the street perspective is active. */
  function update(ctrl, now) {
    const i = sampleIndex(idx, ctrl.s);
    const img = idx.rail.samples[i].image;
    st.gap = !img;
    if (img && img.id !== st.shownId && !st.loading && now - st.lastRequest >= MIN_REQUEST_MS) {
      request(img, now);
    }
    if (st.shown && !st.loading) {
      const bearing = (sampleAt(idx, ctrl.s).heading + ctrl.headingOffset + 360) % 360;
      try {
        viewer.setCenter(centerFor(st.shown, bearing, ctrl.pitchOffset));
      } catch {
        /* viewer not ready */
      }
    }
    return st;
  }

  return {
    viewer,
    state: st,
    update,
    resize: () => viewer.resize(),
  };
}
