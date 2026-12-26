// Bird's-eye journey player: a Rail over Google Photorealistic 3D Tiles.
import * as Cesium from 'cesium';
import 'cesium/Build/Cesium/Widgets/widgets.css';
import './style.css';

import {
  advance,
  createController,
  look,
  resetGaze,
  resume,
  seek,
  setSpeed,
  speedDown,
  speedUp,
  togglePause,
} from './controller.js';
import { createMeshFloor } from './floor.js';
import { loadGoogleTileset } from './google3d.js';
import { composeFrame, createHud } from './hud.js';
import { indexRail, nextStop, sampleAt } from './rail.js';
import { PRESETS, createRig } from './rig.js';
import { createStreetPlayer, nextImageGap, preserveDrawingBufferIn, sampleIndex } from './street.js';
import { createStreetViewPlayer } from './streetview.js';
import { createOfflinePlayer } from './offline.js';
import { createAutopilot } from './autopilot.js';
import { createNarrator } from './narration.js';
import { createRecorder, download } from './recorder.js';
import { applyFrame, parseStudio } from './studio.js';

/* global __GOOGLE_3D_KEY__, __MAPILLARY_TOKEN__ */

// QA: collect page errors, warnings and tile failures (keys redacted) for the gate logs.
const redact = (v) => String(v instanceof Error ? `${v.name}: ${v.message}` : typeof v === 'object' ? JSON.stringify(v)?.slice(0, 400) : v).replace(/key=[^&"'\s]+/g, 'key=REDACTED');
window.__qaErrors = [];
for (const level of ['error', 'warn']) {
  const orig = console[level].bind(console);
  console[level] = (...args) => {
    window.__qaErrors.push({ level, t: Math.round(performance.now()), message: args.map(redact).join(' ') });
    orig(...args);
  };
}
window.addEventListener('error', (e) => window.__qaErrors.push({ level: 'uncaught', message: redact(e.message) }));
window.addEventListener('unhandledrejection', (e) => window.__qaErrors.push({ level: 'rejection', message: redact(e.reason) }));
const DEFAULT_RAIL = 'penn-station-baltimore-to-fort-mchenry-scenic-walk';

async function loadRail() {
  const params = new URLSearchParams(location.search);
  // Offline pano package: the package carries its own Rail and imagery (no key, no network).
  const pkgName = params.get('package');
  if (pkgName) {
    const base = `/packages/${encodeURIComponent(pkgName)}`;
    const res = await fetch(`${base}/package.json`);
    if (!res.ok) throw new Error(`Package ${pkgName} not found (${res.status}); build it with python -m engine package <slug>`);
    const pkg = await res.json();
    // Offline: the story card shows text only; its photo is a link to the source site.
    for (const stop of pkg.rail.stops || []) delete stop.imageUrl;
    return { slug: pkg.rail.slug, idx: indexRail(pkg.rail), params, pkg, pkgBase: base };
  }
  const slug = params.get('rail') || DEFAULT_RAIL;
  const res = await fetch(`/rails/${encodeURIComponent(slug)}.json`);
  if (!res.ok) throw new Error(`Rail ${slug} not found (${res.status}); run the engine plan command first`);
  return { slug, idx: indexRail(await res.json()), params };
}

function showBanner(msg) {
  const el = document.getElementById('banner');
  el.textContent = msg;
  el.hidden = false;
}

function fatal(msg) {
  const el = document.getElementById('error');
  el.textContent = msg;
  el.hidden = false;
}

async function start() {
  const { slug, idx, params, pkg, pkgBase } = await loadRail();
  document.title = `${idx.rail.title} · Journey`;

  const viewer = new Cesium.Viewer('globe', {
    // Plain ellipsoid globe (no Cesium World Terrain), hidden once Google tiles
    // load: they carry their own terrain. It only shows in the keyless fallback.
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
    requestRenderMode: false, // every frame renders: the camera moves continuously
    msaaSamples: 2,
    // Kept so recording can read frames outside Cesium's render callback.
    contextOptions: { webgl: { preserveDrawingBuffer: true } },
  });
  viewer.scene.skyAtmosphere.show = true;
  viewer.scene.screenSpaceCameraController.enableInputs = false; // the controller owns the camera

  let tileset = null;
  let imagery = 'google-3d';
  try {
    // Offline packages need no key: the air view is offered only if 3D Tiles load anyway.
    if (pkg && (params.get('air') === '0' || !__GOOGLE_3D_KEY__)) throw Object.assign(new Error('offline package'), { offline: true });
    tileset = await loadGoogleTileset(Cesium, __GOOGLE_3D_KEY__);
    viewer.scene.primitives.add(tileset);
    viewer.scene.globe.show = false;
    tileset.tileFailed.addEventListener((e) => window.__qaErrors.push({ level: 'tileFailed', message: redact(e.message), url: redact(e.url) }));
  } catch (e) {
    if (pkg) {
      // Offline: no fallback globe either (it would need the network); air is disabled.
      imagery = 'none';
      idx.flatGround = true;
      console.info(`Offline package ${pkg.name}: air view disabled (${e.offline ? 'no key or air=0' : e.message})`);
    } else {
    // Keyless fallback so the controller, rig and HUD still run: a flat globe
    // with OpenStreetMap tiles. No buildings, so there is nothing to clip.
    imagery = 'osm-fallback';
    const why = e?.statusCode === 403 ? 'the browser key refuses this page origin (referrer restriction)' : e.message;
    console.warn(`Google 3D Tiles unavailable: ${why}; using the OpenStreetMap fallback globe`);
    showBanner(`Google 3D Tiles unavailable: ${why}. Showing an OpenStreetMap fallback globe.`);
    viewer.imageryLayers.addImageryProvider(
      new Cesium.OpenStreetMapImageryProvider({ url: 'https://tile.openstreetmap.org/', maximumLevel: 19 }),
    );
    idx.flatGround = true; // the fallback globe has no terrain: ground is the ellipsoid
    }
  }

  // Rail line draped on the tiles, and stop markers.
  const railEntity = viewer.entities.add({
    polyline: {
      positions: idx.rail.samples.filter((_, i) => i % 2 === 0).map((p) => Cesium.Cartesian3.fromDegrees(p.lon, p.lat, p.groundEllM)),
      width: 6,
      clampToGround: true,
      classificationType: Cesium.ClassificationType.BOTH,
      material: new Cesium.ColorMaterialProperty(Cesium.Color.fromCssColorString('#ff3b30').withAlpha(0.75)),
    },
  });
  const stopEntities = idx.stops.map((st, i) =>
    viewer.entities.add({
      position: Cesium.Cartesian3.fromDegrees(st.lon, st.lat, sampleAt(idx, st.s).groundEllM + 18),
      point: { pixelSize: 11, color: Cesium.Color.fromCssColorString('#c2185b'), outlineColor: Cesium.Color.WHITE, outlineWidth: 2, disableDepthTestDistance: Number.POSITIVE_INFINITY },
      label: {
        text: `${i + 1}. ${st.title}`,
        font: '600 14px system-ui, sans-serif',
        fillColor: Cesium.Color.WHITE,
        outlineColor: Cesium.Color.BLACK,
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        pixelOffset: new Cesium.Cartesian2(0, -18),
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 2500),
      },
    }),
  );

  const ctrl = createController(idx, { startS: Number(params.get('s') || 0), speed: Number(params.get('v') || 5) });
  const rig = createRig(viewer.camera);
  if (params.get('preset')) rig.setPreset(params.get('preset'));
  const floor = createMeshFloor(viewer.scene, { exclude: () => [railEntity, ...stopEntities] });
  const hud = createHud(idx, imagery);

  // Telemetry for QA: clearance between the camera and the rendered surface under it.
  const tele = { minClearanceByPreset: {}, framesByPreset: {}, framesBelowFloor: 0, frames: 0, minClearance: Infinity, minClearanceAt: null, raised: 0, samples: [], startedAt: performance.now(), maxSpeed: 0, speeds: new Set(), lastSample: 0 };

  let lastT = performance.now();
  let camH = Number.NaN;
  // Earth Studio playback replaces the chase rig while it runs.
  let studio = null;
  let studioPlay = null;
  const nearestS = (latDeg, lonDeg) => {
    let best = 0;
    let bd = Infinity;
    for (const p of idx.rail.samples) {
      const d = (p.lat - latDeg) ** 2 + ((p.lon - lonDeg) * Math.cos((latDeg * Math.PI) / 180)) ** 2;
      if (d < bd) {
        bd = d;
        best = p.s;
      }
    }
    return best;
  };
  viewer.scene.preUpdate.addEventListener(() => {
    const now = performance.now();
    const dt = Math.min(0.25, (now - lastT) / 1000);
    lastT = now;
    if (studioPlay) {
      // A held frame (QA) stays put; playback advances at the export's frame rate.
      const i = studioPlay.hold ?? Math.floor(((now - studioPlay.t0) / 1000) * studio.fps);
      const c = applyFrame(viewer.camera, studio, i);
      ctrl.s = nearestS(Cesium.Math.toDegrees(c.latitude), Cesium.Math.toDegrees(c.longitude));
      ctrl.velocity = 0;
      studioPlay.frame = i;
      ctrl.studio = true;
      if (studioPlay.hold == null && i >= studio.frames.length - 1) {
        stopStudio();
        hud.toast('Earth Studio camera move finished');
      }
      return;
    }
    advance(ctrl, dt, now / 1000);
    // package/2: the connector clock moves s pano by pano (src/connector.js).
    if (offline?.connector) offline.advance(ctrl, dt, now / 1000);
    const plan = rig.plan(idx, ctrl, dt, floor.bias());
    floor.update(now, plan.probes, { ...plan.here });
    const f = floor.value(dt);
    let want = plan.cam.wantH;
    if (Number.isFinite(f) && want < f + plan.clearance) {
      want = f + plan.clearance;
    }
    // Ease height so floor changes do not jolt; never ease below the hard floor.
    camH = Number.isFinite(camH) ? camH + (want - camH) * Math.min(1, dt * 4) : want;
    const hard = floor.hard();
    if (Number.isFinite(hard) && camH < hard + 1) {
      camH = hard + 1;
      tele.raised += 1;
    }
    const pose = rig.apply(plan, camH, ctrl);
    tele.frames += 1;
    tele.maxSpeed = Math.max(tele.maxSpeed, ctrl.velocity);
    if (Number.isFinite(hard)) {
      const c = camH - hard;
      const pk = rig.state.preset;
      if (!(c >= (tele.minClearanceByPreset[pk] ?? Infinity))) tele.minClearanceByPreset[pk] = Math.round(c * 100) / 100;
      tele.framesByPreset[pk] = (tele.framesByPreset[pk] || 0) + 1;
      if (c < 0) tele.framesBelowFloor += 1;
      if (c < tele.minClearance) {
        tele.minClearance = c;
        tele.minClearanceAt = { s: Math.round(ctrl.s), preset: rig.state.preset, camH: Math.round(camH * 10) / 10, floor: Math.round(hard * 10) / 10 };
      }
    }
    if (now - tele.lastSample > 1000) {
      tele.lastSample = now;
      tele.speeds.add(Math.round(ctrl.velocity));
      tele.samples.push({ t: Math.round((now - tele.startedAt) / 100) / 10, s: Math.round(ctrl.s), v: Math.round(ctrl.velocity * 10) / 10, camH: Math.round(camH * 10) / 10, floor: Number.isFinite(hard) ? Math.round(hard * 10) / 10 : null, preset: rig.state.preset, hdgOff: Math.round(ctrl.headingOffset), dwell: ctrl.dwell?.phase || null });
      if (tele.samples.length > 4000) tele.samples.shift();
    }
    window.__pose = pose;
  });

  // --- street level (Mapillary) on the same controller -----------------------
  const streetHost = document.getElementById('street');
  const offlineHost = document.getElementById('offline');
  const offline = pkg ? createOfflinePlayer({ host: offlineHost, pkg, base: pkgBase, idx }) : null;
  if (offline?.connector) {
    // journey-pano-package/2: the speed (W/S, ?v=) is panos a second; the clock moves s.
    ctrl.external = true;
    if (!params.get('v')) ctrl.targetSpeed = offline.connector.defaultRate;
  }
  const offlineCredit = (pano) => {
    const d = typeof pano.capturedAt === 'number' ? new Date(pano.capturedAt).toISOString().slice(0, 10) : pano.capturedAt || 'date unknown';
    const who = pano.provider === 'mapillary' ? `Mapillary, CC BY-SA 4.0${pano.credit ? ` · @${pano.credit}` : ''}` : `Google Street View${pano.credit ? ` · ${pano.credit}` : ''}`;
    return `${who} · captured ${d} · offline package`;
  };
  if (offline) {
    viewer.scene.postRender.addEventListener(() => {
      if (ctrl.perspective === 'street') offline.update(ctrl);
    });
  }
  const svHost = document.getElementById('sv');
  const gapEl = document.getElementById('gap');
  const hasImagery = idx.rail.samples.some((p) => p.image || p.fallback);
  let street = null;
  // Google Street View fallback (phase 4): built on first use; panoramas load only when reached.
  let sv = null;
  let svCreating = null;
  let svError = null;
  let streetMode = 'air'; // mapillary | streetview | gap | air
  let indoor = null; // {stop, back: perspective to return to}
  const allowContrib = params.get('contrib') === '1';
  preserveDrawingBufferIn(svHost);
  const ensureSv = () => {
    svCreating ||= createStreetViewPlayer({ host: svHost, key: __GOOGLE_3D_KEY__, idx, allowContrib })
      .then((p) => (sv = p))
      .catch((e) => {
        svError = e.message;
        console.error('Street View fallback unavailable:', e.message);
      });
    return svCreating;
  };
  const airAttribution = () => hud.setImagery(imagery === 'google-3d' ? 'Google' : 'OpenStreetMap tiles (fallback)');
  function setPerspective(p) {
    if (pkg) {
      if (p === 'air' && imagery !== 'google-3d') {
        hud.toast('Air view needs Google 3D Tiles, which are unavailable offline');
        return;
      }
      ctrl.perspective = p;
      offlineHost.classList.toggle('on', p === 'street');
      if (p === 'air') airAttribution();
      hud.toast(p === 'street' ? `Street level (offline package, ${offline.panos.length} panoramas)` : "Bird's-eye view");
      return;
    }
    if (p === 'street' && !hasImagery) {
      hud.toast('This Rail has no imagery index; run: python -m engine index <slug>');
      return;
    }
    ctrl.perspective = p;
    if (p === 'street' && !street) street = createStreetPlayer({ host: streetHost, token: __MAPILLARY_TOKEN__, idx });
    streetHost.classList.toggle('on', p === 'street');
    if (p === 'street') street.resize();
    else {
      gapEl.hidden = true;
      svHost.classList.remove('on');
      streetMode = 'air';
      airAttribution();
    }
    hud.toast(p === 'street' ? 'Street level (Mapillary)' : "Bird's-eye view");
  }
  setInterval(() => {
    if (offline) {
      if (ctrl.perspective !== 'street') return;
      const o = offline.state;
      if (o.current && !o.gap) hud.setImagery(offlineCredit(o.current));
      else hud.setImagery('none here (offline package)');
      gapEl.hidden = !o.gap;
      if (o.gap) gapEl.textContent = 'No captured imagery here';
      return;
    }
    if (ctrl.perspective !== 'street' || !street) return;
    const now = performance.now();
    const sample = idx.rail.samples[sampleIndex(idx, ctrl.s)];
    // Mapillary first; Street View where Mapillary has nothing; the air view in true gaps.
    // A refused key (gm_authFailure, e.g. Maps JavaScript API not enabled) makes Street View a gap.
    if (!svError && window.__journeyMapsAuthFailed) {
      svError = 'Google refused the browser key for the Maps JavaScript API (not enabled, or not allowed on this key)';
      showBanner(`Street View fallback unavailable: ${svError}.`);
      indoor = null;
    }
    // Contributor photospheres are off unless ?contrib=1: their tiles answered 429
    // and rendered black on 2026-10-16, which is worse than flying the gap.
    const usable = sample.fallback && (sample.fallback.official || allowContrib);
    streetMode = indoor ? 'streetview' : sample.image ? 'mapillary' : usable && !svError ? 'streetview' : 'gap';
    if (streetMode === 'streetview' && !sv) ensureSv();
    const st = street.update(ctrl, now);
    const svs = streetMode === 'streetview' && sv ? sv.update(ctrl, now) : null;
    const showMly = streetMode === 'mapillary' && !!st.shown;
    const showSv = streetMode === 'streetview' && !!svs?.shownId;
    streetHost.classList.toggle('gap', !showMly);
    svHost.classList.toggle('on', showSv);
    if (streetMode === 'gap') {
      const ahead = nextImageGap(idx, ctrl.s);
      gapEl.textContent = sample.fallback && svError ? 'Street View unavailable here · flying'
        : Number.isFinite(ahead) ? `No street imagery here · flying for ${Math.round(ahead)} m` : 'No street imagery to the end · flying';
    }
    gapEl.hidden = streetMode !== 'gap';
    if (showMly) {
      const d = st.shown.capturedAt ? new Date(st.shown.capturedAt).toISOString().slice(0, 10) : 'date unknown';
      hud.setImagery(`Mapillary, CC BY-SA 4.0${st.shown.creator ? ` · @${st.shown.creator}` : ''} · captured ${d}`);
    } else if (showSv) {
      const f = svs.shown;
      hud.setImagery(`Google Street View${f.copyright ? ` · ${f.copyright}` : ''}${f.date ? ` · ${f.date}` : ''}${indoor ? ` · inside ${indoor.stop.title}` : ''}`);
    } else airAttribution();
  }, 100);

  setInterval(() => hud.update(ctrl, rig, nextStop(idx, ctrl.s, ctrl.visited)), 100);

  // --- narration, ticker, autopilot ------------------------------------------
  const narrator = createNarrator();
  const autopilot = createAutopilot(idx);
  const tickerEl = document.getElementById('ticker');
  const streets = idx.rail.streets || [];
  const streetAt = (sv) => streets.find((x) => sv >= x.s0 && sv <= x.s1)?.name || '';
  const monthYear = (ms) => new Date(ms).toLocaleDateString('en-US', { month: 'short', year: 'numeric' });
  function tickerText() {
    const name = streetAt(ctrl.s);
    const st = street?.state;
    let date = '';
    if (offline && ctrl.perspective === 'street' && offline.state.current && !offline.state.gap) {
      const c = offline.state.current.capturedAt;
      date = `${offline.state.current.provider === 'mapillary' ? 'Mapillary' : 'Street View'} ${typeof c === 'number' ? monthYear(c) : c || ''}`;
    } else if (ctrl.perspective === 'street' && streetMode === 'streetview' && sv?.state.shown?.date) date = `Street View ${sv.state.shown.date}`;
    else if (ctrl.perspective === 'street' && st?.shown && !st.gap) date = `street imagery ${monthYear(st.shown.capturedAt)}`;
    else {
      const img = idx.rail.samples[sampleIndex(idx, ctrl.s)].image;
      if (img?.capturedAt) date = `street imagery here ${monthYear(img.capturedAt)}`;
    }
    return [name, date].filter(Boolean).join(' · ');
  }
  const resumeStop = () => {
    narrator.stop();
    resume(ctrl);
  };
  setInterval(() => {
    const now = performance.now();
    const hold = ctrl.dwell?.phase === 'hold' ? ctrl.dwell.stop : null;
    if (hold) narrator.start(hold, now);
    else if (narrator.state.stopId) narrator.stop();
    autopilot.update(ctrl, hold ? narrator.finished(now) : false, resumeStop);
    // The ticker is quiet between stops and hidden during a dwell (the card speaks then).
    const t = hold ? '' : tickerText();
    tickerEl.textContent = t;
    tickerEl.hidden = !t;
  }, 100);

  // --- recording -------------------------------------------------------------
  const qaSave = params.get('qa');
  const activeCanvas = () => {
    if (offline && ctrl.perspective === 'street') return offline.canvas;
    if (ctrl.perspective === 'street' && streetMode === 'streetview' && sv?.state.shownId) {
      const cs = [...svHost.querySelectorAll('canvas')];
      const big = cs.sort((a, b) => b.width * b.height - a.width * a.height)[0];
      if (big) return big;
    }
    if (ctrl.perspective === 'street' && street?.state.shown && !street.state.gap) {
      const cs = [...streetHost.querySelectorAll('canvas')];
      return cs.sort((a, b) => b.width * b.height - a.width * a.height)[0] || viewer.canvas;
    }
    return viewer.canvas;
  };
  const recorder = createRecorder({
    source: activeCanvas,
    overlay: () => ({
      lines: [idx.rail.title, document.getElementById('dist').textContent, `Speed ${document.getElementById('speed').textContent}`,
        document.getElementById('next').textContent, `View: ${document.getElementById('view').textContent}${autopilot.state.on ? ' · autopilot' : ''}`],
      ticker: tickerEl.hidden ? '' : tickerEl.textContent,
      attribution: document.getElementById('attribution').textContent,
      card: hud.card(),
    }),
    onSaved: async (blob, name) => {
      if (qaSave) {
        // QA runs also keep the file in qa/ through the dev server.
        await fetch(`/__qa/save?name=${encodeURIComponent(name)}`, { method: 'POST', headers: { 'Content-Type': 'video/webm' }, body: blob });
      }
      download(blob, name);
      hud.toast(`Saved ${name} (${(blob.size / 1e6).toFixed(1)} MB)`);
    },
  });
  function toggleRecording() {
    if (recorder.state.recording) {
      recorder.stop();
      return;
    }
    const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    try {
      recorder.start(`${slug}-${ctrl.perspective}-${ts}.webm`);
      hud.toast('Recording (R to stop)');
    } catch (e) {
      hud.toast(e.message, 4000);
      console.error(e);
    }
  }

  async function enterIndoor(stop) {
    const back = ctrl.perspective;
    if (back !== 'street') setPerspective('street');
    await ensureSv();
    if (!sv || !sv.enterIndoor(stop, ctrl)) {
      hud.toast('No panorama at this stop');
      if (back !== 'street') setPerspective(back);
      return;
    }
    indoor = { stop, back };
    hud.toast(`Inside ${stop.title} · Enter to return, Space to continue`);
  }
  function exitIndoor() {
    if (!indoor) return;
    const back = indoor.back;
    indoor = null;
    sv?.exitIndoor();
    if (back !== 'street') setPerspective(back);
    hud.toast('Back on the route');
  }

  // Earth Studio exports load from rails/<name>, or from a path when name starts with '/'.
  const chaseFov = viewer.camera.frustum.fov;
  async function loadStudio(name, geoidOffsetM = idx.geoid) {
    const res = await fetch(name.startsWith('/') ? name : `/rails/${encodeURIComponent(name)}`);
    if (!res.ok) throw new Error(`Earth Studio export ${name} not found`);
    studio = parseStudio(await res.json(), { geoidOffsetM });
    studio.geoidOffsetM = geoidOffsetM;
    if (ctrl.perspective === 'street') setPerspective('air');
    return studio;
  }
  async function playStudio(name) {
    await loadStudio(name);
    studioPlay = { t0: performance.now(), frame: 0, name };
    hud.toast(`Playing Earth Studio camera move (${studio.frames.length} frames)`);
  }
  /** QA: hold Earth Studio frame i (to let tiles settle before a capture). */
  async function holdStudioFrame(name, i, geoidOffsetM = idx.geoid) {
    if (!studio || studioPlay?.name !== name || studio.geoidOffsetM !== geoidOffsetM) await loadStudio(name, geoidOffsetM);
    studioPlay = { t0: performance.now(), frame: i, hold: i, name };
  }
  function stopStudio() {
    studioPlay = null;
    ctrl.studio = false;
    viewer.camera.frustum.fov = chaseFov;
  }

  // QA: ?loop=timer renders from a timer instead of requestAnimationFrame, which
  // a hidden preview pane never fires. The fixed-step controller is unaffected.
  if (params.get('loop') === 'timer') {
    viewer.useDefaultRenderLoop = false;
    const fps = Number(params.get('fps') || 30);
    setInterval(() => {
      try {
        viewer.render();
      } catch (e) {
        console.error(e);
      }
    }, 1000 / fps);
  }

  // --- input -----------------------------------------------------------
  const canvas = viewer.canvas;
  canvas.setAttribute('tabindex', '0');
  canvas.focus();
  window.addEventListener('keydown', (e) => {
    if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
    const k = e.key;
    if (k === 'w' || k === 'W' || k === 'ArrowUp') speedUp(ctrl);
    else if (k === 's' || k === 'S' || k === 'ArrowDown') speedDown(ctrl);
    else if (k === ' ') {
      if (indoor) exitIndoor();
      togglePause(ctrl);
    }
    else if (k === 'Enter') {
      // At a stop with a venue panorama, Enter steps inside; Enter again comes back to the same s.
      if (indoor) exitIndoor();
      else if (ctrl.dwell?.phase === 'hold' && ctrl.dwell.stop.indoorPanos?.length) enterIndoor(ctrl.dwell.stop);
      else resumeStop();
    }
    else if (k === 'ArrowLeft') look(ctrl, -5, 0);
    else if (k === 'ArrowRight') look(ctrl, 5, 0);
    else if (k === 'Home') resetGaze(ctrl);
    else if (PRESETS[k]) {
      rig.setPreset(k);
      hud.toast(`View: ${rig.preset().name}`);
    } else if (k === 'Tab') setPerspective(ctrl.perspective === 'street' ? 'air' : 'street');
    else if (k === 'r' || k === 'R') toggleRecording();
    else if (k === 'a' || k === 'A') hud.toast(autopilot.toggle() ? 'Autopilot on' : 'Autopilot off');
    else if (k === 'm' || k === 'M') hud.toast(narrator.toggleMute() ? 'Narration muted' : 'Narration on');
    else if (k === 'n' || k === 'N') {
      if (ctrl.dwell?.phase === 'hold') resumeStop();
      else narrator.stop();
    } else if (k === 'p' || k === 'P') {
      if (studioPlay) stopStudio();
      else playStudio(params.get('studio') || `${slug}.studio.json`).catch((err) => hud.toast(err.message, 4000));
    }
    else return;
    e.preventDefault();
  });
  // Drag looks around in both perspectives (MapillaryJS's own pointer handling is off).
  // On the Street View host the listeners capture, so Google's own drag never
  // moves the view: the controller's gaze offsets drive the POV in both players.
  for (const el of [canvas, streetHost, svHost, offlineHost]) {
    let drag = null;
    const capture = el === svHost;
    el.addEventListener('pointerdown', (e) => {
      drag = { x: e.clientX, y: e.clientY };
      el.setPointerCapture(e.pointerId);
      if (capture) e.stopPropagation();
    }, { capture });
    el.addEventListener('pointermove', (e) => {
      if (capture) e.stopPropagation();
      if (!drag) return;
      look(ctrl, (e.clientX - drag.x) * 0.25, -(e.clientY - drag.y) * 0.2);
      drag = { x: e.clientX, y: e.clientY };
    }, { capture });
    el.addEventListener('pointerup', () => (drag = null), { capture });
  }
  offlineHost.addEventListener('wheel', (e) => {
    offline?.zoomBy(e.deltaY > 0 ? 1.08 : 1 / 1.08);
    e.preventDefault();
  }, { passive: false });
  canvas.addEventListener('wheel', (e) => {
    rig.zoomBy(e.deltaY > 0 ? 1.1 : 1 / 1.1);
    e.preventDefault();
  }, { passive: false });

  // --- QA hooks (debugging and gate evidence only) --------------------------
  const credits = () => document.querySelector('.cesium-credit-textContainer')?.innerText.replace(/\s+/g, ' ').trim() || (imagery === 'google-3d' ? 'Google' : '');
  window.__journey = {
    slug,
    ctrl,
    rig,
    floor,
    tileset,
    seek: (sv) => seek(ctrl, sv),
    setSpeed: (v) => setSpeed(ctrl, v),
    preset: (n) => rig.setPreset(n),
    look: (h, p) => look(ctrl, h, p),
    resume: () => resume(ctrl),
    autoResume: (sec) => (ctrl.autoResumeSec = sec),
    telemetry: () => ({ ...tele, speeds: [...tele.speeds].sort((a, b) => a - b), floorStats: floor.stats, groundBias: floor.bias(), s: ctrl.s, length: idx.length, arrived: ctrl.arrived, events: ctrl.events.map((e) => ({ type: e.type, s: Math.round(e.s), stop: e.stop?.title })) }),
    resetTelemetry: () => Object.assign(tele, { minClearanceByPreset: {}, framesByPreset: {}, framesBelowFloor: 0, frames: 0, minClearance: Infinity, minClearanceAt: null, raised: 0, samples: [], startedAt: performance.now(), maxSpeed: 0, speeds: new Set() }),
    imagery,
    narrator,
    autopilot,
    recorder,
    toggleRecording,
    playStudio,
    holdStudioFrame,
    stopStudio,
    studioInfo: () => studio && { aim: studio.aim, frames: studio.frames.length, fps: studio.fps, size: studio.size, altitudeDatum: studio.altitudeDatum,
      first: { lat: studio.frames[0].lat, lon: studio.frames[0].lon, alt: studio.frames[0].alt, h: studio.frames[0].h, fwd: studio.frames[0].axes?.fwd, up: studio.frames[0].axes?.up } },
    studio: () => studioPlay && { ...studioPlay, frames: studio.frames.length, target: !!studio.target, source: studio.source },
    ticker: () => tickerEl.textContent,
    perspective: (p) => setPerspective(p),
    streetMode: () => streetMode,
    offline: () => offline && { ...offline.state, current: offline.state.current && { id: offline.state.current.id, s: offline.state.current.s, credit: offline.state.current.credit, capturedAt: offline.state.current.capturedAt }, panos: offline.panos.length, package: pkg.name },
    sv: () => sv && { ...sv.state, errors: [...sv.state.errors], shown: sv.state.shown, svError },
    svError: () => svError || (window.__journeyMapsAuthFailed ? 'gm_authFailure' : null),
    enterIndoor: (stopIndex) => enterIndoor(idx.stops[stopIndex]),
    exitIndoor: () => exitIndoor(),
    street: () => street && { ...street.state, errors: [...street.state.errors] },
    tilesLoaded: () => (tileset ? tileset.tilesLoaded : true),
    viewer,
    async capture(name) {
      const hudLines = [idx.rail.title, document.getElementById('dist').textContent, `Speed ${document.getElementById('speed').textContent}`, document.getElementById('next').textContent, `View: ${document.getElementById('view').textContent}`];
      const card = hud.card();
      // Read the drawing buffer inside postRender, before the browser composites
      // and clears it (the context does not preserve the drawing buffer).
      const png = await new Promise((resolve) => {
        const off = viewer.scene.postRender.addEventListener(() => {
          off();
          resolve(composeFrame(viewer.canvas, { lines: hudLines, card, credits: credits() }));
        });
        viewer.scene.requestRender();
      });
      const r = await fetch(`/__qa/save?name=${encodeURIComponent(name)}`, { method: 'POST', body: png });
      return r.ok ? `qa/${name}` : `save failed ${r.status}`;
    },
    async saveJson(name, obj) {
      const r = await fetch(`/__qa/save?name=${encodeURIComponent(name)}`, { method: 'POST', body: JSON.stringify(obj ?? window.__journey.telemetry(), null, 1) });
      return r.ok ? `qa/${name}` : `save failed ${r.status}`;
    },
  };
}

/**
 * ?qa=gate2: scripted evidence run. Plays the whole rail across 1 to 20 m/s,
 * looks around, pauses at three points to capture frames once tiles settle,
 * captures one stop dwell, and saves telemetry at arrival. Files go to qa/,
 * prefixed gate2- with Google tiles and fallback- without them.
 */
async function gate2Run(J) {
  const prefix = J.imagery === 'google-3d' ? 'gate2' : 'fallback';
  const len = J.ctrl.idx.length;
  const shots = [0.2, 0.52, 0.83].map((f) => Math.round(f * len));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // Capture frames only once the view has streamed in (?settle=<seconds>, default 10).
  const settleS = Number(new URLSearchParams(location.search).get('settle') || 10);
  const settle = async () => {
    for (let i = 0; i < settleS * 4 && !J.tilesLoaded(); i += 1) await sleep(250);
    await sleep(500);
  };
  J.autoResume(4);
  J.resetTelemetry();
  let dwellShot = false;
  let shot = 0;
  const log = [];
  while (!J.ctrl.arrived) {
    const s = J.ctrl.s;
    // Speed schedule: crawl at 1 m/s, cruise at 5, run at 20, a slow 2 m/s stretch mid-route.
    J.setSpeed(s < 60 ? 1 : s < 400 ? 5 : s > len * 0.4 && s < len * 0.4 + 150 ? 2 : 20);
    // Free look: a slow sweep left and right while moving.
    if (!J.ctrl.dwell) J.ctrl.headingOffset = 35 * Math.sin(performance.now() / 4000);
    if (shot < shots.length && s >= shots[shot] && !J.ctrl.dwell) {
      const keep = J.ctrl.targetSpeed;
      J.ctrl.paused = true;
      await sleep(2500); // ease to a stop
      J.ctrl.headingOffset = 0;
      await settle();
      log.push({ file: await J.capture(`${prefix}-point${shot + 1}.png`), s: Math.round(J.ctrl.s), tilesLoaded: J.tilesLoaded(), settleS });
      if (shot === 1) {
        // Eye-level frame with the HUD and attribution, at the same spot.
        J.preset(1);
        await sleep(1500);
        await settle();
        log.push({ file: await J.capture(`${prefix}-eyelevel.png`), s: Math.round(J.ctrl.s), preset: 1 });
        J.preset(2);
        await sleep(1500);
      }
      J.ctrl.paused = false;
      J.setSpeed(keep);
      shot += 1;
    }
    if (!dwellShot && J.ctrl.dwell?.phase === 'hold' && J.ctrl.dwell.stop.index === 1) {
      dwellShot = true;
      J.autoResume(null);
      await sleep(2500); // gaze turns toward the stop
      await settle();
      log.push({ file: await J.capture(`${prefix}-dwell.png`), s: Math.round(J.ctrl.s), stop: J.ctrl.dwell.stop.title });
      J.resume();
      J.autoResume(4);
    }
    await sleep(100);
  }
  const t = J.telemetry();
  const withFloor = t.samples.filter((x) => x.floor != null);
  const clipping = {
    imagery: J.imagery,
    method: 'scene.sampleHeight probes every 120 ms under the camera, 1.5 s ahead of it, and mid sight line; clearance = camera height - highest rendered surface',
    framesMeasured: Object.values(t.framesByPreset).reduce((a, b) => a + b, 0),
    framesBelowFloor: t.framesBelowFloor,
    minClearanceM: Math.round(t.minClearance * 100) / 100,
    minClearanceAt: t.minClearanceAt,
    minClearanceByPreset: t.minClearanceByPreset,
    framesByPreset: t.framesByPreset,
    hardFloorRaises: t.raised,
    probes: t.floorStats,
    groundBiasM: Math.round(t.groundBias * 100) / 100,
    oneHzSamplesWithFloor: withFloor.length,
    oneHzSamplesBelowFloor: withFloor.filter((x) => x.camH < x.floor).length,
    pass: t.framesBelowFloor === 0 && t.arrived,
  };
  await J.saveJson(`${prefix}-clipping.json`, clipping);
  await J.saveJson(`${prefix}-errors.json`, window.__qaErrors);
  await J.saveJson(`${prefix}-telemetry.json`, { imagery: J.imagery, captures: log, ...t, samples: t.samples });
  console.info(`gate2 run complete: ${prefix}-telemetry.json`);
}

start()
  .then(() => {
    const q = new URLSearchParams(location.search);
    if (q.get('perspective') === 'street' || q.get('package')) window.__journey.perspective('street');
    if (new URLSearchParams(location.search).get('qa') === 'gate2') gate2Run(window.__journey).catch(console.error);
  })
  .catch((e) => {
  console.error(e);
  fatal(e.message);
});
