// Mesh capture page (phase 9, the hybrid bake): Google Photorealistic 3D Tiles
// drawn deterministically for the renderer. The driver
// (player/scripts/mesh_capture.mjs) sets a camera pose, waits until every tile
// that pose needs has loaded, and screenshots the canvas, one view at a time.
//
// - No render loop: each frame is drawn by settle() at a fixed clock time, so
//   lighting never changes between frames and nothing renders between poses.
// - Tile selection is fixed (no dynamic or foveated screen-space error, no
//   request culling while moving, no skipped levels), so the level of detail
//   is a function of the pose and a frame is written only once its tiles are in:
//   no half-loaded frames and no detail popping in mid-shot.
// - Cesium's credit bar is hidden from the picture; credits() hands its text to
//   the renderer, which burns the Google attribution into every output frame.
import * as Cesium from 'cesium';
import 'cesium/Build/Cesium/Widgets/widgets.css';
import { loadGoogleTileset } from './google3d.js';

const q = new URLSearchParams(location.search);
const host = document.getElementById('globe');
const DEG = Math.PI / 180;
const TIME = Cesium.JulianDate.fromIso8601('2026-06-21T16:00:00Z'); // noon EDT, fixed
const st = { ready: false, error: null, renders: 0, settleMs: 0, poses: 0 };
let viewer = null;
let tileset = null;

function size(w, h) {
  host.style.width = `${w}px`;
  host.style.height = `${h}px`;
  if (viewer) viewer.resize();
}

async function init(opts = {}) {
  const w = Number(opts.w || q.get('w') || 1024);
  const h = Number(opts.h || q.get('h') || 1024);
  size(w, h);
  viewer = new Cesium.Viewer(host, {
    baseLayer: false,
    geocoder: false,
    baseLayerPicker: false,
    homeButton: false,
    sceneModePicker: false,
    navigationHelpButton: false,
    animation: false,
    timeline: false,
    fullscreenButton: false,
    infoBox: false,
    selectionIndicator: false,
    useDefaultRenderLoop: false,
    useBrowserRecommendedResolution: false,
    msaaSamples: 4,
    contextOptions: { webgl: { preserveDrawingBuffer: true } },
  });
  const scene = viewer.scene;
  scene.globe.show = false; // the tiles carry their own terrain
  scene.skyAtmosphere.show = true;
  scene.fog.enabled = true;
  scene.screenSpaceCameraController.enableInputs = false;
  scene.postProcessStages.fxaa.enabled = true;
  viewer.clock.currentTime = TIME;
  viewer.clock.shouldAnimate = false;
  tileset = await loadGoogleTileset(Cesium, __GOOGLE_3D_KEY__);
  Object.assign(tileset, {
    maximumScreenSpaceError: Number(opts.sse || q.get('sse') || 8),
    // Distance-only (a function of the pose, so still deterministic): coarser tiles toward the horizon.
    dynamicScreenSpaceError: true,
    foveatedScreenSpaceError: false,
    cullRequestsWhileMoving: false,
    skipLevelOfDetail: false,
    preferLeaves: false,
    progressiveResolutionHeightFraction: 0,
    cacheBytes: 1024 * 1024 * 1024,
    maximumCacheOverflowBytes: 512 * 1024 * 1024,
  });
  tileset.tileFailed.addEventListener((e) => {
    st.tileFailed = (st.tileFailed || 0) + 1;
    st.lastTileError = String(e.message || '').slice(0, 160);
  });
  scene.primitives.add(tileset);
  st.ready = true;
  return { w, h, sse: tileset.maximumScreenSpaceError };
}

/** Camera at lon/lat/h (ellipsoid metres), compass heading, pitch (down < 0), roll, in degrees; fov across the wider side. */
function pose(p) {
  const cam = viewer.camera;
  if (p.fov) cam.frustum.fov = p.fov * DEG;
  cam.frustum.near = p.near || 0.2;
  cam.setView({
    destination: Cesium.Cartesian3.fromDegrees(p.lon, p.lat, p.h),
    orientation: { heading: (p.heading || 0) * DEG, pitch: (p.pitch || 0) * DEG, roll: (p.roll || 0) * DEG },
  });
  st.poses += 1;
}

const tick = () => new Promise((r) => setTimeout(r, 4));

/** Draw until the tileset has nothing left to load for this pose (two loaded draws in a row). */
async function settle({ maxMs = 20000, minDraws = 2 } = {}) {
  const t0 = performance.now();
  let loadedRun = 0;
  let draws = 0;
  while (performance.now() - t0 < maxMs) {
    viewer.scene.render(TIME);
    draws += 1;
    loadedRun = tileset.tilesLoaded ? loadedRun + 1 : 0;
    if (loadedRun >= minDraws) break;
    if (!loadedRun) await tick(); // let tile requests land; a loaded pose just draws again
  }
  const ms = performance.now() - t0;
  st.renders += draws;
  st.settleMs += ms;
  return { ms: Math.round(ms), draws, loaded: loadedRun >= minDraws };
}

/**
 * Pose, settle and save one view in a single call: the canvas is encoded here and POSTed to the
 * dev server (/__mesh/save, under data/), which skips the DevTools screenshot and its base64.
 */
async function shoot(view, { dir, quality = 0.93, maxMs = 20000 } = {}) {
  pose(view);
  const s = await settle({ maxMs });
  const t1 = performance.now();
  const blob = await new Promise((r) => viewer.canvas.toBlob(r, 'image/jpeg', quality));
  const res = await fetch(`/__mesh/save?dir=${encodeURIComponent(dir)}&name=${encodeURIComponent(view.name)}.jpg`, { method: 'POST', body: blob });
  if (!res.ok) throw new Error(`save ${view.name}: ${res.status}`);
  return { ...s, shotMs: Math.round(performance.now() - t1) };
}

/**
 * Gate 11: the mesh surface seen by the current pose on an nx x ny grid of pixels, as [lon, lat, h] (ellipsoid
 * metres) or null where the ray hits sky. Call after settle(); uses the depth buffer (scene.pickPosition).
 */
function depthGrid(nx = 64, ny = 64) {
  const scene = viewer.scene;
  if (!scene.pickPositionSupported) throw new Error('pickPosition unsupported');
  const out = [];
  const w = scene.canvas.clientWidth;
  const h = scene.canvas.clientHeight;
  const c2 = new Cesium.Cartesian2();
  const carto = new Cesium.Cartographic();
  for (let j = 0; j < ny; j += 1) {
    for (let i = 0; i < nx; i += 1) {
      c2.x = ((i + 0.5) / nx) * w;
      c2.y = ((j + 0.5) / ny) * h;
      const p = scene.pickPosition(c2);
      if (!p) {
        out.push(null);
        continue;
      }
      Cesium.Cartographic.fromCartesian(p, Cesium.Ellipsoid.WGS84, carto);
      out.push([carto.longitude / DEG, carto.latitude / DEG, carto.height]);
    }
  }
  return out;
}

/** Heights of the rendered mesh at points [{lat, lon}] (most detailed tiles), ellipsoid metres or null. */
async function groundAt(points) {
  const carto = points.map((p) => Cesium.Cartographic.fromDegrees(p.lon, p.lat));
  // The sampler's tiles load only while the scene renders, and this page has no render loop.
  let done = false;
  const job = viewer.scene.sampleHeightMostDetailed(carto).finally(() => { done = true; });
  while (!done) {
    viewer.scene.render(TIME);
    await tick();
  }
  const out = await job;
  return out.map((c) => (c && Number.isFinite(c.height) ? c.height : null));
}

/** This frame's credits (on screen and in the lightbox) as plain text: Cesium's credit bar is hidden from the picture. */
function credits() {
  const cur = viewer.creditDisplay._currentFrameCredits || {};
  // Values are {credit, count}; Google asks for its data credits most frequent first.
  const all = [...(cur.screenCredits?.values || []), ...(cur.lightboxCredits?.values || [])].sort((a, b) => (b.count || 0) - (a.count || 0));
  const parts = [];
  const logos = [];
  for (const e of all) {
    const doc = new DOMParser().parseFromString((e.credit || e).html || '', 'text/html');
    const t = doc.body.textContent.replace(/\s+/g, ' ').trim();
    if (t) parts.push(t);
    for (const img of doc.querySelectorAll('img')) logos.push(img.alt || img.title || 'logo');
  }
  return { text: [...new Set(parts)].join(' · '), logos };
}

/**
 * Between chunks of one session: unload every tile the last frame did not select, so the cache does not grow from
 * chunk to chunk. The root tileset is NOT requested again (that is a billed session).
 */
function trim() {
  const before = Math.round(tileset.totalMemoryUsageInBytes / 1048576);
  tileset.trimLoadedTiles();
  viewer.scene.render(TIME);
  return { beforeMB: before, afterMB: Math.round(tileset.totalMemoryUsageInBytes / 1048576) };
}

window.__mesh = {
  st,
  trim,
  init: (o) => init(o).catch((e) => { st.error = String(e?.message || e); throw e; }),
  size,
  pose,
  settle,
  shoot,
  groundAt,
  depthGrid,
  credits,
  stats: () => ({ ...st, cacheMB: tileset ? Math.round(tileset.totalMemoryUsageInBytes / 1048576) : 0 }),
};
