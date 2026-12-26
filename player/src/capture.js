// Street View capture page (phase 7, the owner's personal offline journeys).
// One StreetViewPanorama with the browser key; the driver
// (player/scripts/sv_capture.mjs) sets a pano id and a set of 90° POVs and
// screenshots each. The stitcher masks Google's logo and copyright strip and
// fills it from overlapping views; the package keeps the copyright and the
// player shows it.
import { loadMapsApi } from './streetview.js';

const host = document.getElementById('pano');
const q = new URLSearchParams(location.search);
host.style.width = `${Number(q.get('w') || 1024)}px`;
host.style.height = `${Number(q.get('h') || 1024)}px`;

const st = { ready: false, status: null, panoId: null, panoChanges: 0, objects: 0, error: null };
let pano = null;

async function init() {
  await loadMapsApi(__GOOGLE_3D_KEY__);
  if (window.__journeyMapsAuthFailed) throw new Error('gm_authFailure');
  const { StreetViewPanorama } = await window.google.maps.importLibrary('streetView');
  pano = new StreetViewPanorama(host, {
    disableDefaultUI: true,
    clickToGo: false,
    linksControl: false,
    addressControl: false,
    motionTracking: false,
    showRoadLabels: false,
    scrollwheel: false,
    visible: true,
  });
  st.objects += 1;
  pano.addListener('status_changed', () => { st.status = pano.getStatus(); });
  pano.addListener('pano_changed', () => { st.panoId = pano.getPano(); st.panoChanges += 1; });
  st.ready = true;
}

/** Show a pano; resolves with its status and Google's own metadata. */
function show(id) {
  return new Promise((resolve) => {
    st.status = null;
    const t0 = performance.now();
    const done = () => {
      const loc = pano.getLocation();
      resolve({ status: st.status, panoId: pano.getPano(), ms: Math.round(performance.now() - t0),
        lat: loc?.latLng?.lat(), lon: loc?.latLng?.lng(), description: loc?.description || null,
        copyright: document.querySelector('.gm-style-cc')?.textContent || null });
    };
    const poll = setInterval(() => {
      if (st.status && (st.status !== 'OK' || pano.getPano() === id)) { clearInterval(poll); done(); }
      else if (performance.now() - t0 > 15000) { clearInterval(poll); done(); }
    }, 50);
    pano.setPano(id);
  });
}

function view(heading, pitch, zoom) {
  pano.setPov({ heading, pitch });
  pano.setZoom(zoom);
  return new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(pano.getZoom()))));
}

/** The panos Google links from the one shown (arrows), with their descriptions. */
function links() {
  return (pano.getLinks() || []).map((l) => ({ pano: l.pano, heading: l.heading, description: l.description || null }));
}

/** Official Google panos near each point via StreetViewService (not billed; no panorama is shown).
 *  sources: [GOOGLE] where the API offers it, so contributor photospheres are left out. */
async function probe(points, radius = 15) {
  await loadMapsApi(__GOOGLE_3D_KEY__);
  const { StreetViewService } = await window.google.maps.importLibrary('streetView');
  const sv = new StreetViewService();
  const src = window.google.maps.StreetViewSource || {};
  const out = [];
  for (const [lat, lng] of points) {
    const req = { location: { lat, lng }, radius, preference: 'nearest' };
    if (src.GOOGLE) req.sources = [src.GOOGLE];
    else if (src.OUTDOOR) req.source = src.OUTDOOR;
    try {
      const { data } = await sv.getPanorama(req);
      out.push({ lat, lng, panoId: data.location.pano, plat: data.location.latLng.lat(), plng: data.location.latLng.lng(),
        date: data.imageDate || null, copyright: data.copyright || null, description: data.location.description || null });
    } catch (e) {
      out.push({ lat, lng, panoId: null, error: String(e.code || e.message || e).slice(0, 60) });
    }
  }
  return { googleSourceFilter: !!src.GOOGLE, out };
}

// Metadata only (links graph for pass grouping): a StreetViewService and no
// StreetViewPanorama, so nothing is loaded that Dynamic Street View bills
// (its trigger is instantiating a panorama object).
let svc = null;

async function initService() {
  await loadMapsApi(__GOOGLE_3D_KEY__);
  if (window.__journeyMapsAuthFailed) throw new Error('gm_authFailure');
  const { StreetViewService } = await window.google.maps.importLibrary('streetView');
  svc = new StreetViewService();
  st.ready = true;
}

/** A pano's metadata: position, month, copyright, linked panos and the other dates at its spot. */
async function meta(id) {
  try {
    const { data } = await svc.getPanorama({ pano: id });
    const loc = data.location || {};
    // data.time (undocumented) lists the panos of other dates at this spot; the date sits under a minified key.
    const time = (data.time || []).map((t) => {
      const d = Object.values(t).find((v) => v instanceof Date);
      return { pano: t.pano, date: d ? `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` : null };
    });
    return { status: 'OK', panoId: loc.pano, lat: loc.latLng?.lat(), lon: loc.latLng?.lng(), description: loc.description || null,
      date: data.imageDate || null, copyright: data.copyright || null,
      links: (data.links || []).map((l) => ({ pano: l.pano, heading: l.heading })), time };
  } catch (e) {
    return { status: e?.code || String(e?.message || e).slice(0, 80) };
  }
}

/** Links (the road's own arrows) of known pano ids via StreetViewService, by id (not billed). */
async function linkInfo(ids) {
  await loadMapsApi(__GOOGLE_3D_KEY__);
  const { StreetViewService } = await window.google.maps.importLibrary('streetView');
  const sv = new StreetViewService();
  const out = [];
  for (const id of ids) {
    try {
      const { data } = await sv.getPanorama({ pano: id });
      out.push({ panoId: id, shownId: data.location.pano, centerHeading: data.tiles?.centerHeading ?? null,
        date: data.imageDate || null, links: (data.links || []).map((l) => ({ pano: l.pano, heading: l.heading, description: l.description || null })) });
    } catch (e) {
      out.push({ panoId: id, error: String(e.code || e.message || e).slice(0, 60) });
    }
  }
  return { out };
}

window.__cap = { init, initService, meta, show, view, links, probe, linkInfo, st };
