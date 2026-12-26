// Google Street View fallback: where the Rail has no Mapillary image but the
// index found a Street View panorama (metadata only, pano id), show it in a
// StreetViewPanorama on the same controller. Panoramas load only when the
// traveller reaches them, at most one new pano every MIN_REQUEST_MS and only
// after moving MIN_MOVE_M, because Dynamic Street View loads are billed.
// Google's own logo and copyright stay visible; the HUD repeats the copyright.
import { sampleAt } from './rail.js';
import { sampleIndex } from './street.js';

const MIN_REQUEST_MS = 1200;
const MIN_MOVE_M = 12;
let mapsLoading = null;

export function loadMapsApi(key) {
  if (window.google?.maps?.importLibrary) return Promise.resolve();
  if (!key) return Promise.reject(new Error('GOOGLE_MAPS_API_KEY is not set'));
  mapsLoading ||= new Promise((resolve, reject) => {
    window.__journeyMapsReady = resolve;
    // Called by the Maps JavaScript API when the key is refused.
    window.gm_authFailure = () => {
      window.__journeyMapsAuthFailed = true;
      console.error('Google Maps JavaScript API refused the browser key (gm_authFailure)');
    };
    const s = document.createElement('script');
    s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(key)}&v=weekly&loading=async&callback=__journeyMapsReady`;
    s.async = true;
    s.onerror = () => reject(new Error('Maps JavaScript API failed to load'));
    document.head.appendChild(s);
  });
  return mapsLoading;
}

export async function createStreetViewPlayer({ host, key, idx, allowContrib = false }) {
  await loadMapsApi(key);
  const { StreetViewPanorama } = await window.google.maps.importLibrary('streetView');
  const pano = new StreetViewPanorama(host, {
    disableDefaultUI: true,
    clickToGo: false,
    linksControl: false,
    addressControl: false,
    motionTracking: false,
    showRoadLabels: false,
    visible: true,
  });
  const st = { shownId: null, shown: null, loads: 0, lastRequest: 0, lastS: -Infinity, gap: true, indoor: null, errors: [] };
  pano.addListener('status_changed', () => {
    const s = pano.getStatus();
    if (s && s !== 'OK') {
      st.errors.push(`status ${s} for ${st.shownId}`);
      console.warn(`Street View pano ${st.shownId}: ${s}`);
    }
  });

  function show(fb) {
    pano.setPano(fb.panoId);
    st.shownId = fb.panoId;
    st.shown = fb;
    st.loads += 1;
  }

  function setPov(ctrl, heading) {
    pano.setPov({ heading: (heading + 360) % 360, pitch: Math.max(-80, Math.min(80, ctrl.pitchOffset)) });
  }

  /** Called on a timer while the street perspective shows the fallback. */
  function update(ctrl, now) {
    if (st.indoor) {
      setPov(ctrl, st.indoor.heading + ctrl.headingOffset);
      return st;
    }
    let fb = idx.rail.samples[sampleIndex(idx, ctrl.s)].fallback;
    if (fb && !fb.official && !allowContrib) fb = null;
    st.gap = !fb;
    if (fb && fb.panoId !== st.shownId && now - st.lastRequest >= MIN_REQUEST_MS
        && (Math.abs(ctrl.s - st.lastS) >= MIN_MOVE_M || !st.shownId)) {
      st.lastRequest = now;
      st.lastS = ctrl.s;
      show(fb);
    }
    if (st.shownId) setPov(ctrl, sampleAt(idx, ctrl.s).heading + ctrl.headingOffset);
    return st;
  }

  /** Step inside a stop's panorama; returns false when the stop has none. */
  function enterIndoor(stop, ctrl) {
    const p = stop.indoorPanos?.[0];
    if (!p) return false;
    st.indoor = { stop, heading: sampleAt(idx, ctrl.s).heading, prevId: st.shownId };
    show({ ...p, provider: 'streetview' });
    return true;
  }

  function exitIndoor() {
    st.indoor = null;
    st.shownId = null; // the outdoor pano for this s reloads on the next update
  }

  return { pano, state: st, update, enterIndoor, exitIndoor };
}
