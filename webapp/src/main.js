// V-tour: the owner's private tour app. Sign-in gate, then three places (the nav, or the keys L, N, P):
// the Library (#library), New tour (#new, #new/<request id>: src/gen/) and the player (any other URL;
// the tour from ?tour=<slug>, Mount Vernon by default) with Walk, Ride and look-around on the street,
// the drone's-eye film synced beside it (when the tour has one), and the films' minimap.

import { DEFAULT_TOUR, DEMO } from './config.js';
import { routeOf } from './gen/route.js';
import { signedIn, signInWithGoogle, signOutNow, tourSource, localMode } from './firebase.js';
import { createTrack } from './tour/track.js';
import {
  createTour, update, press, release, view, canLook, zoomLook, syncState, walkPace, rideSpeed, rideEntry, begin, holdAtPhoto,
  setStepMode, setStride, setMode, gaitMotion, jumpTo, running, movePace, atPano,
  stopNav, stopNavTarget, spurPaced,
} from './tour/controller.js';
import { createGait, stepGait, gaitOffsets } from './tour/gait.js';
import { createDroneSync } from './tour/sync.js';
import { createPanoView, FADE_MS } from './view/pano.js';
import { createFetcher } from './net/fetcher.js';
import { createClipPlayer } from './view/clips.js';
import { preloadPlan, pickPano } from './tour/preload.js';
import { createDronePanel, figureShown, seekLanding } from './view/drone.js';
import { createDroneSource } from './view/droneSource.js';
import { createStopVideos, stopVideoKey, createNarrationDuck } from './tour/stopVideos.js';
import { createVideoWindow } from './view/videoWindow.js';
import { placeWindow, bearingTo, streetAnchor, createFixedPlace, liveLeader } from './view/videoPlace.js';
import { legSwing } from './view/figure.js';
import { vfovOf } from './view/frustum.js';
import { pitchAlpha, placePitch, drawPitchScale, vcovOf } from './view/instruments.js';
import { filmsOf, filmKeyFor, spareStep } from './tour/films.js';
import { createTerrainGrid } from './view/ground.js';
import { ambientIndex, visibleAt, placeLabels, drawLabels, labelAt, labelBudget, minImportance, viewPoint, INSET_BUDGET, createAccentKeeper, createInsetGate, placeLinks } from './tour/ambient.js';
import { speedText, ladderIdx } from './tour/speeds.js';
import { createMinimap, liftOver } from './view/minimap.js';
import { creditLine, nextStopHud, nextStopLine, spurLine } from './tour/droneled.js';
import { insetIndex, createInsetPicker, insetWants, insetYaw, photoS, photoLimits, INSET_FAST_MPS } from './tour/inset.js';
import { setTitle, langName } from './lang.js';
import { drawArm } from './view/arm.js';
import { createGestures } from './input/gestures.js';
import {
  streetGesture, backButton, rideAction, rideStatus, nextLayout, lookedAway, pumpTaps, LAYOUT_LABEL,
} from './input/controls.js';

const $ = (id) => document.getElementById(id);
const COARSE = !!window.matchMedia?.('(pointer: coarse)').matches; // a finger, not a mouse
const SETTINGS_KEY = 'vtour.settings.v1';
const settings = {
  sway: true, swayAmp: 1, arm: true, armAmp: 1, vehicle: true, centred: false, trail: false, figure: false, labels: true, layout: 'sbs', minimap: true, vol: 0.9,
  stepMode: 'stride', strideM: 0.75, pipCorner: 'tr',
  ...(() => { try { return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); } catch { return {}; } })(),
};
const saveSettings = () => { try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch { /* private mode */ } };

const SCREENS = ['signin', 'loading', 'app', 'library', 'newtour', 'seedlab'];
let screen = 'loading';
function show(id) {
  screen = id;
  for (const s of SCREENS) $(s).hidden = s !== id;
  document.body.classList.toggle('playing', id === 'app');
  const place = id === 'loading' ? 'app' : id;
  for (const b of document.querySelectorAll('#nav button')) {
    if (b.dataset.go === place) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  }
}

const HASH = { library: '#library', newtour: '#new', app: '#play' };

let player = null; // the player, once started (it starts on first visit)
let lastScreen = null;
async function go() {
  const r = routeOf(location.hash, location.search);
  if (DEMO && r.screen !== 'app') r.screen = 'library'; // nothing here to make a tour with
  const from = lastScreen;
  lastScreen = r.screen;
  $('nav').hidden = false;
  if (r.screen === 'app') {
    if (!player) player = startPlayer();
    else show(playerScreen);
    return;
  }
  show(r.screen);
  if (r.screen === 'seedlab') {
    const { showSeedlab } = await import('./seed/lab.js');
    await showSeedlab({ net });
    return;
  }
  const ui = await import('./gen/screens.js');
  if (r.screen === 'library') await ui.showLibrary();
  else await ui.showNewTour(r.id, { opened: from !== 'newtour' });
}
let playerScreen = 'loading';

async function boot() {
  show('loading');
  $('signin-btn').onclick = () => signInWithGoogle().catch((e) => { $('signin-msg').textContent = e.message; });
  try {
    await signedIn({ onSignInScreen: (msg) => { $('signin-msg').textContent = msg; show('signin'); } });
  } catch (e) {
    $('loading-msg').textContent = e.message;
    return;
  }
  for (const b of document.querySelectorAll('#nav button')) b.addEventListener('click', () => { location.hash = HASH[b.dataset.go]; });
  // L, N, P: the three places (not while typing in a field).
  window.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.composedPath()[0].closest?.('input, textarea, select, [contenteditable]')) return;
    const to = { l: 'library', n: 'newtour', p: 'app' }[e.key.toLowerCase()];
    if (!to || (DEMO && to === 'newtour')) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (to !== (screen === 'loading' ? 'app' : screen)) location.hash = HASH[to];
  }, { capture: true });
  window.addEventListener('hashchange', go);
  if (DEMO) (await import('./demo.js')).startDemo();
  await go();
}

// Every request to the storage host goes through one fetcher (src/net/fetcher.js): at most 4 at a
// time, each abortable and timed out, so the browser's 6 connections to that host are never all held.
const net = createFetcher({ maxActive: 4 });
window.__vtourNet = net;

/** The loading screen says what failed (or what it is still waiting for) and offers to try again. */
function loadingProblem(msg) {
  $('loading-msg').textContent = msg;
  if (!$('loading-retry')) {
    const b = document.createElement('button');
    b.id = 'loading-retry';
    b.type = 'button';
    b.textContent = 'Try again';
    b.onclick = () => location.reload();
    $('loading-msg').after(b);
  }
}

async function startPlayer() {
  show('loading');
  playerScreen = 'loading';
  const slug = new URLSearchParams(location.search).get('tour') || DEFAULT_TOUR;
  // Never a loading screen for ever: after 60 s it says what is still outstanding.
  const watchdog = setTimeout(() => {
    if (playerScreen !== 'loading') return;
    const s = net.snapshot();
    loadingProblem(`The tour is taking too long to load (${s.active.length ? `waiting on ${s.active.map((a) => `${a.label} ${a.ageS} s`).join(', ')}` : 'nothing in flight'}). The storage host may be slow.`);
  }, 60000);
  const src = await tourSource(slug, net);
  // JSON (the manifest above all) is revalidated on every load: Storage serves the package with
  // max-age=86400, and a cached manifest kept the old film (no segments) for up to a day after an upload.
  const getJson = async (p) => net.json(await src.url(p), { priority: 0, label: p, init: { cache: 'no-cache' } });
  $('loading-msg').textContent = 'Loading the tour…';
  let man;
  try {
    man = await getJson('manifest.json');
  } catch (e) {
    clearTimeout(watchdog);
    if (e?.name === 'FetchTimeout' || /HTTP 5/.test(e?.message || '')) loadingProblem(`The tour could not be loaded: ${e.message}.`);
    else $('loading-msg').textContent = `The tour "${slug}" is not available yet (${e.code || e.message}).`;
    return;
  }
  // Dev only: ?fixture=stop-videos adds placeholder videos to the Canton stops (dev/fixtures).
  if (import.meta.env.DEV && new URLSearchParams(location.search).get('fixture') === 'stop-videos') {
    const fx = (await import('../dev/fixtures/stop-videos.json')).default;
    if (fx.slug === slug) for (const st of man.stops || []) Object.assign(st, fx.stops[st.title] || {});
  }
  if (DEMO) (await import('./demo.js')).tourWords(man);
  // A tour may have no drone film (drone null, hasDrone false) and no minimap (minimap null); a
  // manifest without hasClips / hasDrone (Mount Vernon's) has both (docs/VTOUR-GENERATE.md).
  const hasDrone = man.hasDrone !== false && !!man.drone;
  let droneTrack = null;
  let inlay = null;
  let base = null;
  try {
    [droneTrack, inlay] = await Promise.all([hasDrone ? getJson(man.drone.track) : null, man.minimap ? getJson(man.minimap.inlay) : null]);
    if (man.minimap) {
      base = new Image();
      base.src = URL.createObjectURL(await net.blob(await src.url(man.minimap.base), { priority: 0, label: man.minimap.base }));
      await base.decode().catch(() => {});
    }
  } catch (e) {
    clearTimeout(watchdog);
    loadingProblem(`The tour could not be loaded: ${e?.message || e}.`);
    return;
  }
  clearTimeout(watchdog);
  start({ man, src, droneTrack: hasDrone ? droneTrack : null, inlay, base, slug });
}

/** Text for the HUD's innerHTML (its markup is ours; titles come from the manifest). */
const escapeHtml = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

async function start({ man, src, droneTrack, inlay, base }) {
  playerScreen = 'app';
  if (routeOf(location.hash).screen === 'app') show('app');
  document.title = `V-tour: ${man.title}`;
  // The route's own line (the drone track's, else the minimap's): a drone-led tour's position across
  // its far steps follows it.
  const routeLine = droneTrack?.route?.map((r) => ({ s: r[0], lat: r[1], lon: r[2] }))
    || inlay?.route?.map((r) => ({ lat: r[0], lon: r[1], s: r[2] })) || null;
  const track = createTrack(man, { route: routeLine });
  const tour = createTour(track, { stepMode: settings.stepMode, strideM: settings.strideM });
  const gait = createGait();
  // A file's URL (Storage's download URL on the hosted app): null until it resolves; a failed lookup is
  // asked again after a growing backoff, and never holds up any other file.
  const urls = new Map(); // path -> {u, pending, tries, retryAt}
  const url = (p) => {
    if (!p) return null;
    let e = urls.get(p);
    if (!e) {
      e = { u: null, pending: false, tries: 0, retryAt: 0 };
      urls.set(p, e);
    }
    if (e.u) return e.u;
    if (!e.pending && performance.now() >= e.retryAt) {
      e.pending = true;
      src.url(p).then((u) => { e.u = u; }, (err) => {
        e.tries += 1;
        e.retryAt = performance.now() + Math.min(30000, 1000 * 2 ** (e.tries - 1));
        console.warn('[vtour] no URL yet for', p, err?.code || err?.message);
      }).finally(() => { e.pending = false; });
    }
    return null;
  };
  const fetchBlob = (u, o) => net.blob(u, o);
  const pano = createPanoView($('pano'), { fetchBlob });
  const clips = createClipPlayer([$('clipA'), $('clipB'), $('clipC')], { fetchBlob });
  // No drone film: the panel, its layout button and the D key are gone, the street view has the
  // screen. No minimap: none drawn (and nothing to click).
  const hasDrone = !!droneTrack;
  const sync = hasDrone ? createDroneSync(droneTrack, track.stops.map((st) => ({ i: st.i, s: st.panoS })), track.sMin, track.sMax) : null;
  // Two film elements: the one shown, and a spare a speed switch readies its film in (tour/films.js).
  const dvids = [$('dvideo'), $('dvideo2')];
  let dvideo = dvids[0];
  // The drone film through Media Source Extensions (view/droneSource.js): whole segments fetched
  // through the fetcher and appended, so no <video> ever points at a storage URL (a progressive
  // <video src> left unread range responses that stalled the host's one HTTP/2 connection). A tour
  // without segments, or a browser without MSE, shows no film: the panel says so.
  let droneSrc = null;
  const makeFilmSource = (v, segs) => createDroneSource(v, segs, { fileUrl: (p) => src.url(p), fetchBuf: (u, o) => net.blob(u, o).then((b) => b.arrayBuffer()) });
  if (hasDrone) {
    let segs = man.drone.segments || null;
    const segsParam = new URLSearchParams(location.search).get('segs');
    if (import.meta.env.DEV && segsParam) {
      // Dev only: a segment index of the package's to try before the manifest has one (e.g. drone/seg-w1/segments.json).
      segs = await src.url(segsParam).then((u) => net.json(u, { priority: 0, label: segsParam })).catch(() => null);
    }
    droneSrc = segs ? makeFilmSource(dvideo, segs) : null;
    if (!droneSrc) {
      $('dnote').textContent = segs ? 'No drone film on this device (no Media Source support)' : 'The drone film is not ready for streaming yet';
      $('dnote').hidden = false;
    }
  }
  const DETACH_AFTER = 3; // consecutive storage timeouts: abort the film's segment fetches (that frees the host)
  const RESUME_AFTER_MS = 20000; // and carry on once requests answer again, no sooner than this
  const droneWatch = { detached: false, detachedAt: 0, detaches: 0, resumes: 0, lastUpdate: 0 };
  function watchDrone(now, ss) {
    if (!droneSrc) return;
    if (!droneWatch.detached && net.stats.consecutiveTimeouts >= DETACH_AFTER) {
      droneWatch.detached = true;
      droneWatch.detachedAt = now;
      droneWatch.detaches += 1;
      droneSrc.pause();
      pendingFilm?.src.pause();
      $('dnote').textContent = 'Drone paused: the storage host is not answering';
      $('dnote').hidden = false;
      console.warn('[vtour] storage requests timing out: drone segment fetches aborted');
      return;
    }
    if (droneWatch.detached) {
      if (net.stats.consecutiveTimeouts === 0 && now - droneWatch.detachedAt > RESUME_AFTER_MS && net.stats.done > 0) {
        droneWatch.detached = false;
        droneWatch.resumes += 1;
        $('dnote').hidden = true;
        droneSrc.resume();
        pendingFilm?.src.resume();
        drone.resync();
      }
      return;
    }
    // The segments around the film time the place wants (four times a second is plenty).
    if (now - droneWatch.lastUpdate < 250) return;
    droneWatch.lastUpdate = now;
    const tb = sync.droneTime(ss.s, ss.stop, ss.dwellT);
    droneSrc.update(film.map.toFilm(tb));
    pendingFilm?.src.update(pendingFilm.map.toFilm(tb));
  }
  // --- ride speeds and their films (tour/speeds.js, tour/films.js) ---------------------------------
  // Each speed plays its film: the base film (at the speed's rate) or worker2's pre-rendered one. A switch
  // keeps the tourer's place: the new film is readied in the spare element at the same place (its clock
  // mapped through the base film's), paused a moment ahead of where the ride is going, and swapped in as
  // the ride reaches that frame, so the picture moves on by at most a frame of the new film.
  const films = hasDrone ? filmsOf(man) : new Map();
  const film = { key: 'base', map: films.get('base')?.map || { toFilm: (t) => t, toBase: (t) => t }, fps: man.drone?.fps || 30 };
  let pendingFilm = null; // {key, video, src, map, fps, lastWant, lastT}
  const filmStats = { switches: 0, aborted: 0, last: null };
  function dropPending() {
    if (!pendingFilm) return;
    pendingFilm.src.destroy();
    pendingFilm.video.removeAttribute('src');
    pendingFilm.video.load();
    pendingFilm = null;
    filmStats.aborted += 1;
  }
  function stepFilms(now, ss) {
    if (!droneSrc || droneWatch.detached || films.size < 2) return;
    // Standing, paused or held at a stop: the film shown stays; riding, the speed's own.
    const wantKey = tour.paused || tour.dwell || rideSpeed(tour) === 0 ? film.key : filmKeyFor(films, rideEntry(tour));
    if (pendingFilm && pendingFilm.key !== wantKey) dropPending();
    if (wantKey === film.key) return;
    const tb = sync.droneTime(ss.s, ss.stop, ss.dwellT);
    if (!pendingFilm) {
      const f = films.get(wantKey);
      const v = dvids.find((x) => x !== dvideo);
      const s = f ? makeFilmSource(v, f.segments) : null;
      if (!s) return;
      pendingFilm = { key: wantKey, video: v, src: s, map: f.map, fps: f.fps, lastWant: null, lastT: now, t0: now };
      s.update(f.map.toFilm(tb));
    }
    const p = pendingFilm;
    const v = p.video;
    const want = p.map.toFilm(tb);
    const dtS = Math.max(1e-3, (now - p.lastT) / 1000);
    const vel = p.lastWant == null ? 0 : (want - p.lastWant) / dtS; // film seconds a second at this place
    p.lastWant = want;
    p.lastT = now;
    if (v.readyState < 1 || v.seeking) return;
    // Swap when the waiting frame is at the place (within a frame, or a frame-loop step: tour/films.js).
    const step = spareStep({ cur: v.currentTime, want, vel, dtS, frame: 1 / (p.fps || 30), ready: v.readyState >= 2 });
    if (step.action === 'swap') {
      swapFilm(p, tb, vel);
      return;
    }
    if (step.action === 'seek') v.currentTime = seekLanding(v.buffered, step.to);
  }
  function swapFilm(p, tb, vel) {
    const old = { video: dvideo, src: droneSrc, key: film.key };
    const shownT = p.video.currentTime;
    Object.assign(film, { key: p.key, map: p.map, fps: p.fps });
    drone.setFilm(p.video, p.map, p.key, vel);
    p.video.style.transformOrigin = old.video.style.transformOrigin;
    p.video.style.transform = old.video.style.transform;
    p.video.classList.remove('spare');
    old.video.classList.add('spare');
    old.video.style.transform = '';
    old.video.pause();
    old.src.destroy();
    old.video.removeAttribute('src');
    old.video.load();
    dvideo = p.video;
    droneSrc = p.src;
    pendingFilm = null;
    filmStats.switches += 1;
    // How far (base film seconds) the frame swapped in is from the place: within a frame of the new film.
    filmStats.last = { from: old.key, to: p.key, offBaseS: +(p.map.toBase(shownT) - tb).toFixed(3), tookMs: Math.round(performance.now() - p.t0) };
  }
  const drone = hasDrone ? createDronePanel(dvideo, $('doverlay'), { sync, route: droneTrack.route, hfov: man.drone.hfovDeg })
    : { setCentred() {}, update() {}, draw() {}, setTerrain() {}, setGround() {}, setFilm() {}, placePoint: () => null, restPoint: () => null, figurePx: () => null, stats: {} };
  const minimap = inlay && base ? createMinimap($('minimap'), inlay, base, man.minimap.supersample || 2, { titles: track.stops.map((st) => st.title) })
    : { layout() {}, draw() {}, pick: () => null, clientAt: () => null };
  // A drone-led tour (manifest layout "drone-led", with its film): the drone panel is the main view and
  // the street view a small inset ('led'); the HUD, the minimap, the stop label and Start live on the
  // drone panel; it rides only (no Walk) and has one layout.
  const droneLed = track.droneLed && hasDrone;
  const layoutMode = () => (droneLed ? 'led' : hasDrone ? settings.layout : 'off');
  document.body.classList.toggle('nodrone', !hasDrone);
  document.body.classList.toggle('droneled', droneLed);
  $('t-layout').hidden = !hasDrone || droneLed;
  $('opt-layout').closest('label')?.toggleAttribute('hidden', !hasDrone || droneLed);
  $('t-mode').hidden = droneLed;
  if (droneLed) for (const id of ['hud', 'minimap', 'mmctl', 'stoplabel', 'begin']) $('dstage').append($(id));
  // The drone-led inset between stops (the owner, 2026-11-21: the lower left never repeats the minimap):
  // the street-level panorama nearest s (tour/inset.js), from the tour's inset.json (worker2's dense
  // capture, loaded after the start) or, until then and without one, the manifest's own panoramas.
  let insetIx = insetIndex(track.panos.map((p, k) => ({ ...p, k, headingTrusted: track.headingTrusted(k) })));
  let insetPicker = createInsetPicker(insetIx);
  let insetSource = 'manifest';
  let insetShown = null; // {j, d, size} while the inset shows a panorama between stops
  let insetOff = false;
  // Ambient place labels (tour/ambient.js): worker3's places and worker2's visibility, loaded after the start.
  // Dev only: ?ambient=1 reads ambient.json and ambient-view.json from the package before the manifest lists them.
  let ambIx = null;
  {
    const devAmb = import.meta.env.DEV && new URLSearchParams(location.search).get('ambient') === '1';
    const files = man.ambient?.places && man.ambient?.view ? [man.ambient.places, man.ambient.view] : devAmb ? ['ambient.json', 'ambient-view.json'] : null;
    if (hasDrone && files) {
      Promise.all(files.map((f) => src.url(f).then((u) => net.json(u, { priority: 3, label: f, init: { cache: 'no-cache' } }))))
        .then(([a, v]) => { ambIx = ambientIndex(a, v); }, (e) => console.warn('[vtour] the place labels did not load', e?.message || e));
    }
  }
  const measureCtx = document.createElement('canvas').getContext('2d');
  const measured = new Map();
  const measure = (text, font) => {
    const key = `${font}|${text}`;
    let w = measured.get(key);
    if (w == null) {
      measureCtx.font = font;
      w = measureCtx.measureText(text).width;
      if (measured.size > 4000) measured.clear();
      measured.set(key, w);
    }
    return w;
  };
  let dronePlaced = [];
  const placeDots = new Map(); // place -> the dot the drone view last drew it at
  let droneLabelDebug = null; // checks: the drone view's candidates and avoided rects, last frame
  // The orientation instruments (view/instruments.js): the ground compass (drawn by the drone view, at the
  // shutter point) and the pitch scale for the street view, drawn here every frame.
  let instrState = { compass: null, pitch: null };
  const sizeCanvas = (cv, box) => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const W = Math.round(box.w * dpr);
    const H = Math.round(box.h * dpr);
    if (cv.width !== W || cv.height !== H) {
      cv.width = W;
      cv.height = H;
    }
    Object.assign(cv.style, { left: `${box.x}px`, top: `${box.y}px`, width: `${box.w}px`, height: `${box.h}px` });
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, box.w, box.h);
    return ctx;
  };
  function drawInstruments(now) {
    // The ground compass: the drone view draws it (checks: its state).
    instrState.compass = layoutMode() !== 'off' && droneSrc && !card.videoOpen ? drone.instruments?.() ?? null : null;
    const ds = $('dstage');
    // The pitch scale: while (and PITCH_HOLD_MS after) the street view is dragged, pinched or zoomed.
    const ps = $('pitchscale');
    const alpha = streetView && !insetOff ? pitchAlpha(now, lookGestureT) : 0;
    const stg = $('stage');
    if (!(alpha > 0) || stg.closest('[hidden]') || !stg.clientWidth) {
      ps.hidden = true;
      instrState.pitch = null;
      return;
    }
    const sr = stg.getBoundingClientRect();
    // Above the centre screen in the triptych (over the drone view); beside the single inset otherwise.
    const keep = ['stoplabel', 'vwin', 'hud'].map((id) => $(id)).filter((el) => el && !el.hidden && !el.closest('[hidden]'))
      .map((el) => el.getBoundingClientRect()).filter((r) => r.width && r.height).map((r) => ({ x: r.left - 3, y: r.top - 3, w: r.width + 6, h: r.height + 6 }));
    const box = placePitch(sr, { vw: innerWidth, minTop: (tri ? ds.getBoundingClientRect().top : 0) + 4, above: tri, avoid: keep });
    ps.hidden = !box;
    if (!box) {
      instrState.pitch = null;
      return;
    }
    const pitch = +streetView.pitch || 0;
    const cov = streetView.vcov ?? 90;
    drawPitchScale(sizeCanvas(ps, box), box.w, box.h, { pitch, cov, alpha });
    instrState.pitch = { box, side: box.side, alpha: +alpha.toFixed(2), pitch: +pitch.toFixed(1), cov };
  }
  let insetPlaced = [];
  const accents = createAccentKeeper(); // one colour per place in both views
  const insetGate = createInsetGate(); // the inset labels only what the drone view labels
  const labelOf = (i, x, y, dist) => {
    const p = ambIx.place(i);
    return { i, x, y, dist, importance: +p.importance || 0, title: p.title || '', detail: p.kindLabel || p.kind || '' };
  };
  // Panel rects to keep labels off (relative to host): the HUD, the minimap, the inset, the stop label, the video window.
  // Where a dot is hidden (no label for it): those rects 8 px wider all round, and the ones at the top of the
  // panel (the HUD, the top bar, the panel's name) reaching up to its top edge.
  const dotAvoidOf = (rects) => rects.map((r) => {
    const top = r.y < 90 ? 0 : r.y - 8;
    return { x: r.x - 8, y: top, w: r.w + 16, h: r.y + r.h + 8 - top };
  });
  const avoidIn = (host, ids) => {
    const hr = host.getBoundingClientRect();
    const out = [];
    for (const id of ids) {
      const el = document.getElementById(id) || document.querySelector(id);
      if (!el || el.hidden || el.closest('[hidden]')) continue;
      const r = el.getBoundingClientRect();
      if (r.width && r.height) out.push({ x: r.left - hr.left - 4, y: r.top - hr.top - 4, w: r.width + 8, h: r.height + 8 });
    }
    return out;
  };
  function paintDroneLabels(ctx, project, w, h, tb) {
    dronePlaced = [];
    if (!settings.labels || !ambIx || card.videoOpen) return;
    const here = track.latLonAt(tour.s);
    const cands = [];
    for (const { i, dot: d } of visibleAt(ambIx, tb)) {
      placeDots.set(i, d); // the dot it is drawn at (an area's row dot): its card's map link goes there
      const p = project(d[0], d[1], d[2]);
      if (p) cands.push(labelOf(i, p[0], p[1], bearingTo(here.lat, here.lon, d[0], d[1]).dist));
    }
    const avoid = avoidIn($('dstage'), ['hud', 'minimap', 'stoplabel', 'vwin', 'nav', 'dnote', '#dstage .dlabel', 'pitchscale']);
    // The ground compass and its bearing (drawn just before this, in this frame).
    const gc = drone.instruments?.();
    if (gc?.box) avoid.push(gc.box);
    if (droneLed) {
      // The inset sits over the drone panel's lower left.
      const sr = $('street').getBoundingClientRect();
      const dr = $('dstage').getBoundingClientRect();
      avoid.push({ x: sr.left - dr.left - 4, y: sr.top - dr.top - 4, w: sr.width + 8, h: sr.height + 8 });
    }
    const v = Math.abs(tour.v);
    const dotAvoid = dotAvoidOf(avoid);
    droneLabelDebug = { w, h, cands: cands.map((c) => ({ title: c.title, x: Math.round(c.x), y: Math.round(c.y), importance: c.importance })), avoid, dotAvoid };
    dronePlaced = placeLabels(cands, { w, h, budget: labelBudget(v), measure, avoid, dotAvoid, minImp: minImportance(v) });
    accents.assign(dronePlaced, performance.now());
    insetGate.noteDrone(dronePlaced, performance.now());
    drawLabels(ctx, dronePlaced);
  }
  function paintInsetLabels() {
    const cv = $('slabels');
    const w = cv.clientWidth;
    const h = cv.clientHeight;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
    }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    insetPlaced = [];
    const sv = streetView;
    if (!settings.labels || !ambIx || !sv || sv.trusted === false || insetOff || !w || !h) return;
    const rows = ambIx.panos.get(String(sv.id));
    if (!rows?.length) return;
    // The screens as one strip (the triptych: left, centre, right, each w wide; else the centre alone), so
    // the budget and the placement are shared; no card straddles two screens.
    const screens = tri ? [{ dyaw: -sv.hfov, x0: 0 }, { dyaw: 0, x0: w }, { dyaw: sv.hfov, x0: 2 * w }] : [{ dyaw: 0, x0: 0 }];
    const cx0 = tri ? w : 0;
    const cands = [];
    const now = performance.now();
    for (const [i, bearing, elev, dist] of rows) {
      // Only a place the drone view is labelling (decided earlier this frame), within the gate's grace.
      if (!insetGate.allows(i, now)) continue;
      for (const sc of screens) {
        const p = viewPoint(bearing, elev, { yaw: sv.yaw + sc.dyaw, pitch: sv.pitch || 0, hfov: sv.hfov, vfov: vfovOf(sv.hfov, w / h), w, h });
        if (p) {
          cands.push(labelOf(i, p.x + sc.x0, p.y, dist));
          break;
        }
      }
    }
    const avoid = avoidIn($('stage'), ['credit', 'pitchscale']).map((r) => ({ ...r, x: r.x + cx0 }));
    if (tri) for (const x of [w, 2 * w]) avoid.push({ x: x - 3, y: -10, w: 6, h: h + 20 }); // the seams
    const v = Math.abs(tour.v);
    insetPlaced = placeLabels(cands, { w: screens.length * w, h, budget: labelBudget(v, INSET_BUDGET), measure, avoid, minImp: minImportance(v) });
    accents.assign(insetPlaced, performance.now());
    // Each screen draws its own (the centre on its label layer, the sides over their copies of the panorama).
    const onScreen = (k) => insetPlaced.filter((p) => p.x >= screens[k].x0 && p.x < screens[k].x0 + w);
    ctx.save();
    ctx.translate(-cx0, 0);
    drawLabels(ctx, onScreen(tri ? 1 : 0));
    ctx.restore();
    if (tri) {
      for (const [k, id] of [[0, 'tri-l'], [2, 'tri-r']]) {
        const side = $(id);
        const sctx = side.getContext('2d');
        const sx = side.width / w;
        sctx.save();
        sctx.setTransform(sx, 0, 0, side.height / h, -screens[k].x0 * sx, 0);
        drawLabels(sctx, onScreen(k));
        sctx.restore();
      }
    }
  }
  /** Where a press lands in the street strip's label coordinates (the triptych's three screens side by side). */
  function stripPoint(e) {
    if (tri && (e.target.id === 'tri-l' || e.target.id === 'tri-r')) {
      // offsetX/Y are in the (rotated) canvas's own box.
      return [e.offsetX + (e.target.id === 'tri-r' ? 2 * triW : 0), e.offsetY];
    }
    const r = $('slabels').getBoundingClientRect();
    return [e.clientX - r.left + (tri ? triW : 0), e.clientY - r.top];
  }
  // A place's card: a click on a label's dot or card pauses the ride; closing it resumes.
  let ambOpen = null; // {i, resume}
  function openPlace(i) {
    const p = ambIx?.place(i);
    if (!p) return;
    const el = $('ambcard');
    el.querySelector('.ac-kind').textContent = p.kindLabel || p.kind || '';
    setTitle(el.querySelector('.ac-title'), p, '', { wrap: true });
    el.querySelector('.ac-desc').textContent = p.description || '';
    el.querySelector('.ac-extract').textContent = p.wikipedia?.extract || '';
    el.querySelector('.ac-extract').hidden = !p.wikipedia?.extract;
    // A machine translation (worker3's wikipedia.machineTranslated): said so, with the article's language.
    const tr = p.wikipedia?.extract && p.wikipedia?.machineTranslated;
    el.querySelector('.ac-note').textContent = tr ? `translated from ${langName(p.wikipedia.lang) || 'the original'}` : '';
    el.querySelector('.ac-note').hidden = !tr;
    // Other places folded into this one (alsoHere: the same spot), by name.
    const also = (p.alsoHere || []).map((x) => x?.title).filter(Boolean);
    el.querySelector('.ac-also').textContent = also.length ? `Also here: ${also.join(' · ')}` : '';
    el.querySelector('.ac-also').hidden = !also.length;
    // Links out (placeLinks): Wikipedia, else Wikidata; Google Maps at the dot drawn (an area's row dot); OSM.
    const links = placeLinks(p, placeDots.get(i) || ambIx.dot(i));
    el.querySelector('.ac-links').replaceChildren(...links.map((l) => {
      const a = document.createElement('a');
      a.href = l.href;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = l.label;
      return a;
    }));
    const resume = ambOpen ? ambOpen.resume : !tour.paused && !tour.dwell;
    tour.paused = true;
    ambOpen = { i, resume };
    el.hidden = false;
  }
  function closePlace() {
    if (!ambOpen) return;
    const { resume } = ambOpen;
    ambOpen = null;
    $('ambcard').hidden = true;
    if (resume) tour.paused = false;
  }
  $('ambcard').querySelector('.ac-close').onclick = closePlace;
  // The package's terrain grid (worker2's manifest.terrain), when it has one: the beam lies on it off the road.
  if (hasDrone && man.terrain?.file) {
    src.url(man.terrain.file).then((u) => net.blob(u, { priority: 3, label: man.terrain.file })).then((b) => b.arrayBuffer()).then((buf) => {
      const grid = createTerrainGrid(man.terrain, buf);
      if (grid) drone.setTerrain(grid);
      else console.warn('[vtour] the terrain grid does not match its header; the route ground stands in');
    }, (e) => console.warn('[vtour] the terrain grid did not load; the route ground stands in', e?.message || e));
  }
  // MSFS's own ground along the route (worker2's manifest.ground, compass option A): the compass, the tourer,
  // the trail and the stops' anchors sit on the film's ground, not ours.
  if (hasDrone && man.ground?.file) {
    src.url(man.ground.file).then((u) => net.json(u, { priority: 3, label: man.ground.file, init: { cache: 'no-cache' } })).then((d) => {
      if (!drone.setGround(d)) console.warn('[vtour] the sim ground file does not check out; the route ground stands in');
    }, (e) => console.warn('[vtour] the sim ground did not load; the route ground stands in', e?.message || e));
  }
  if (droneLed && man.inset?.file) {
    src.url(man.inset.file).then((u) => net.json(u, { priority: 3, label: man.inset.file, init: { cache: 'no-cache' } })).then((d) => {
      const list = Array.isArray(d?.panos) ? d.panos : null;
      if (!list?.length) return;
      insetIx = insetIndex(list);
      insetPicker = createInsetPicker(insetIx);
      insetSource = man.inset.file;
    }, (e) => console.warn('[vtour] the inset list did not load; the manifest\'s panoramas stand in', e?.message || e));
  }
  // An inset entry's texture key and file: a manifest panorama shares the street view's own.
  const heldStopOf = () => (tour.dwell ? tour.dwell.stop : Math.abs(tour.v) < 0.05 ? track.stopAt(tour.s)?.i ?? null : null);
  const ikey = (j, size) => {
    const e = insetIx.entries[j];
    return e.k != null ? `${e.k}:${size}` : `in:${e.id ?? `${j}@${e.s}`}:${size}`;
  };
  const ifile = (j, size) => {
    const e = insetIx.entries[j];
    return size === 'lo' ? e.lo || null : e.file;
  };
  const insetReady = (j) => pano.ready(ikey(j, 'lo')) || pano.ready(ikey(j, 'hi'));
  if (!inlay) $('opt-minimap').closest('label')?.toggleAttribute('hidden', true);
  // Narration: one <audio> element for every stop, unlocked by the Start tap (iOS lets an element
  // that has played from a tap play again later without one; a new Audio() per stop would not).
  const narr = $('narr');
  const narration = new Map();
  // Narration bytes through the fetcher too, played from blob URLs, and only asked for when the stop
  // is near (they share the link with the panos): the first stop's at once, then the next stop's
  // within NARR_AHEAD_M. One that is not in yet when its stop is reached plays when it arrives.
  const NARR_AHEAD_M = 250;
  const narrAsked = new Set();
  function wantNarration(st, priority = 4) {
    if (!st?.narration || narrAsked.has(st.i)) return;
    narrAsked.add(st.i);
    src.url(st.narration).then((u) => net.blob(u, { priority, label: st.narration })).then((b) => {
      narration.set(st.i, URL.createObjectURL(b));
      if (tour.dwell?.stop === st.i && narr.dataset.stop !== String(st.i)) playNarration(st.i);
    }, (e) => {
      narrAsked.delete(st.i); // asked again next time it is near
      console.warn('[vtour] narration', st.narration, e?.message);
    });
  }
  if (track.stops[0]) wantNarration(track.stops[0], 0.5);

  // A stop's videos (tour/stopVideos.js, view/videoWindow.js): at every stop with videos, its top
  // video sits in a window in the drone panel over the place it shows (the street view when there is
  // no drone film), placed every frame (view/videoPlace.js). A stop with a default video holds, its
  // window in place of the narration; one without plays its narration with the window offered. Play
  // embeds it there (youtube-nocookie, only now) and the tour, the narration and the drone film hold
  // still until it is closed. A stop without videos is narrated as before.
  const stopVid = createStopVideos();
  // Dev only: ?fakeyt=1 plays a local stand-in for the YouTube embed (dev/fake-yt.html) that reports its
  // time the way the IFrame API does, for the captions checks without YouTube.
  const FAKE_YT = import.meta.env.DEV && new URLSearchParams(location.search).has('fakeyt');
  const card = createVideoWindow({
    thumbUrl: (p) => src.url(p).then((u) => net.blob(u, { priority: 4, label: p })).then((b) => URL.createObjectURL(b)),
    // vid2lang's captions for a video: a package file, fetched like the thumbnails.
    captionsFile: (p) => (import.meta.env.DEV && p.startsWith('dev/fixtures/')
      ? fetch(`/${p}`).then((r) => r.json()) // dev: the stop-video fixture's captions
      : src.url(p).then((u) => net.json(u, { priority: 4, label: p }))),
    embedOrigin: FAKE_YT ? location.origin : 'https://www.youtube-nocookie.com',
    on: {
      play: () => playVideo(),
      next: () => { closeVideo(); stopVid.next(); renderCard(); },
      prev: () => { closeVideo(); stopVid.prev(); renderCard(); },
      read: () => readInstead(),
      hide: () => { closeVideo(); stopVid.leave(); tour.holdDwell = false; renderCard(); },
      close: () => closeVideo(),
      full: () => (card.videoOpen ? card.toggleFullscreen() : playVideo(true)),
      // The captions band appeared, changed height or went: the window grows by it, so place it again.
      resize: () => {
        fixedPlace.reset();
        placeVideo();
      },
    },
  });
  function renderCard() {
    const st = stopVid.state;
    card.render({ ...st, playing: card.videoOpen }, st.stop != null ? track.stops.find((x) => x.i === st.stop) || '' : '');
    document.body.classList.toggle('videoopen', card.videoOpen);
    placeVideo();
  }
  // Which panel holds the window: the drone panel while its film shows and the window fits in it,
  // else the street view.
  const DRONE_HOST_MIN = { w: 300, h: 170 };
  function videoHost() {
    const d = $('dstage');
    if (layoutMode() !== 'off' && droneSrc && !droneWatch.detached && d.clientWidth >= DRONE_HOST_MIN.w && d.clientHeight >= DRONE_HOST_MIN.h) return d;
    return $('stage');
  }
  let streetLook = null; // the street view's last look: {yaw, pitch, fov, heading (the pano's) | null}
  // What the street view is looking at, for the drone view's pyramid (view/frustum.js): {lat, lon, s, yaw,
  // pitch, hfov, trusted} of the panorama shown (a clip: the tourer's place), or null when nothing is shown.
  let streetView = null;
  let panoAspect = 16 / 9;
  const lookOf = (p, yaw, pitch, hfov, trusted) => (p && Number.isFinite(+p.lat) && Number.isFinite(+p.lon)
    ? { id: p.id ?? `${p.lat},${p.lon}`, lat: +p.lat, lon: +p.lon, s: +p.s, yaw, pitch, hfov, trusted, vcov: vcovOf(p) } : null);
  const placeStats = { host: null, side: null, hint: null, anchor: null };
  // In the drone panel the window is placed once per stop, for the frame the film comes to rest at
  // there (the end of the stop's dwell, or the stop's own frame without one), clear of where the
  // place passes on the way (a drone orbiting the stop), and kept: a film still settling never moves
  // it, only the leader's dot follows the place. It is placed again for a resize, another panel, the
  // centred zoom toggled, or another stop.
  const fixedPlace = createFixedPlace();
  const PATH_STEP_S = 0.5;
  function restFilmT(stop) {
    // In the stop's dwell: its last dwell frame (the film plays the dwell, then holds it). Back at the
    // stop without a dwell: the stop's own frame, as the film's target is then.
    if (sync.dwells.has(stop.i) && tour.dwell?.stop === stop.i) return sync.droneTime(stop.panoS, stop.i, 1e9);
    return sync.droneTime(stop.panoS);
  }
  function droneRestPlace(stop, W, H, extraH = 0) {
    // What the drone view marks (the pyramid's apex at the panorama shown, or the tourer) is kept clear of.
    const here = track.latLonAt(tour.s);
    const fig = settings.figure ? { lat: here.lat, lon: here.lon, s: tour.s } : { lat: here.lat, lon: here.lon, s: tour.s, compass: true };
    const tEnd = restFilmT(stop);
    const rest = drone.restPoint(tEnd, stop, stop.panoS, fig);
    if (!rest) return null;
    // Where the place passes from now (the film's target) to rest.
    const tNow = sync.droneTime(tour.s, tour.dwell?.stop ?? null, tour.dwell?.t ?? 0);
    const path = [];
    for (let t = Math.min(tNow, tEnd); t < tEnd; t += PATH_STEP_S) {
      const q = drone.restPoint(t, stop, stop.panoS, fig);
      if (q?.anchor) path.push(q.anchor);
    }
    const p = placeWindow({ panelW: W, panelH: H, anchor: rest.anchor, behind: rest.behind, avoid: rest.avoid, path, extraH });
    return { ...p, restAnchor: rest.anchor, avoid: rest.avoid, pathN: path.length };
  }
  function placeVideo() {
    const st = stopVid.state;
    if (!st.open) {
      fixedPlace.reset();
      return;
    }
    if (card.fullscreen) return; // moving a full-screen element would end its full screen
    const host = videoHost();
    card.attach(host);
    const W = host.clientWidth;
    let H = host.clientHeight;
    // The triptych along the drone panel's bottom: the window keeps above it.
    if (tri && host.id === 'dstage') {
      const sTop = $('street').getBoundingClientRect().top - host.getBoundingClientRect().top;
      if (sTop > 120) H = Math.min(H, Math.floor(sTop - 8));
    }
    if (!W || !H) return;
    const stop = track.stops.find((x) => x.i === st.stop);
    const known = stop && Number.isFinite(stop.lat) && Number.isFinite(stop.lon);
    let p;
    let anchor = null;
    if (host.id === 'dstage') {
      const extraH = card.bandH;
      const key = `${st.stop}|${W}x${H}|${settings.centred ? 'c' : 'f'}|${known ? 'k' : 'u'}|${extraH}`;
      p = fixedPlace.get(key, () => (known ? droneRestPlace(stop, W, H, extraH) : placeWindow({ panelW: W, panelH: H, extraH })));
      if (!p) return;
      // The window stays; the leader's dot goes to where the place is in the frame shown now.
      anchor = known ? drone.placePoint(stop.lat, stop.lon, stop.panoS) : null;
      p = { ...p, leader: known ? liveLeader(p, anchor, W, H) : null };
    } else {
      fixedPlace.reset();
      let behind = false;
      // Not from a panorama whose north is unknown: its bearing to the place means nothing.
      const shownK = shownPano ? shownPano.k : lastView?.kind === 'pano' ? lastView.k : null;
      if (known && streetLook && (shownK == null || track.headingTrusted(shownK))) {
        // The bearing from where the tourer stands to the place, through the look the street view is
        // coming to (an easing turn does not drag the window; a look around does move it).
        const L = tour.lookTarget;
        const look = L && streetLook.heading != null
          ? { yaw: (streetLook.heading + L.yaw + 360) % 360, pitch: L.pitch, fov: L.fov } : streetLook;
        // From the tourer's place (the drone view's eye).
        const here = track.latLonAt(tour.s);
        const { bearing, dist } = bearingTo(here.lat, here.lon, stop.lat, stop.lon);
        const a = streetAnchor({ yaw: look.yaw, pitch: look.pitch, hfov: look.fov, w: W, h: H, bearing, dist });
        behind = a.behind;
        anchor = a.behind ? null : a;
      }
      p = placeWindow({ panelW: W, panelH: H, anchor, behind, extraH: card.bandH });
    }
    card.place(p);
    Object.assign(placeStats, { host: host.id, side: p.side, hint: p.hint, anchor: anchor && !anchor.behind ? { x: Math.round(anchor.x), y: Math.round(anchor.y) } : null,
      rest: p.restAnchor ? { x: Math.round(p.restAnchor.x), y: Math.round(p.restAnchor.y) } : null, pathN: p.pathN ?? null,
      win: { x: p.x, y: p.y, w: p.w, h: p.h }, panel: { w: W, h: H }, avoid: p.avoid ?? null, key: fixedPlace.key });
  }
  // Back at a stop's pano without its dwell (walking back into a stop one has left, or standing there
  // again): its videos are offered again; walked away from (over 1 m), the card goes.
  let reoffered = null;
  function watchStopCard() {
    const shownStop = stopVid.state.stop;
    if (shownStop != null && tour.dwell?.stop !== shownStop) {
      const st = track.stops.find((x) => x.i === shownStop);
      if (!st || Math.abs(tour.s - st.panoS) > 1) {
        closeVideo(false);
        stopVid.leave();
        renderCard();
      }
    }
    if (tour.dwell) reoffered = tour.dwell.stop; // this visit has had its card: not again until walked away
    if (tour.dwell || tour.step || tour.stride || tour.pending || card.videoOpen || Math.abs(tour.v) > 1e-6 || tour.brakeTo != null) return;
    // Standing where a stop holds (its own s on a drone-led tour, wherever its panorama is).
    const st = track.stopAt(tour.s);
    if (!st) {
      reoffered = null;
      return;
    }
    if (reoffered === st.i || stopVid.state.stop === st.i) return;
    reoffered = st.i;
    stopVid.arrive(st);
    renderCard();
  }
  // An offered stop (narrated, no default): Play pauses the narration and holds the stop; closing the
  // video carries the narration on from where it paused and lets the stop go on.
  const duck = createNarrationDuck(); // tour/stopVideos.js: the rule, tested there
  function playVideo(full = false) {
    // The embed reports its time to this origin (the captions band); dev ?fakeyt=1: the local stand-in.
    let url = stopVid.play({ origin: location.origin });
    if (!url) return;
    if (FAKE_YT) url = `${location.origin}/dev/fake-yt.html${new URL(url).search}`;
    release(tour, 'ArrowUp');
    release(tour, 'ArrowDown');
    release(tour, 'Shift');
    const d = duck.play(stopVid.state, { playing: !narr.paused, stop: narr.dataset.stop ?? null });
    if (d.hold) tour.holdDwell = true;
    if (d.pause) narr.pause();
    if (!dvideo.paused) dvideo.pause();
    card.openVideo(url, stopVid.state.current?.title);
    renderCard();
    // From a key or a click: the press is the gesture full screen needs.
    if (full) card.toggleFullscreen();
  }
  /** resume: false when leaving the stop (its narration does not come back). */
  function closeVideo(resume = true) {
    if (!card.videoOpen) return;
    stopVid.close();
    card.closeVideo();
    last = performance.now(); // the tour carries on from now, not from before the video
    const d = duck.close({ resume, narrStop: narr.dataset.stop ?? null });
    if (d.release) tour.holdDwell = false;
    if (d.play) {
      narr.volume = settings.vol;
      narr.play().catch(() => {});
    }
    renderCard();
  }
  function readInstead() {
    const i = stopVid.state.stop;
    closeVideo();
    stopVid.leave();
    renderCard();
    if (i == null) return;
    // The narration gets its whole dwell (Ride moves on after it, as at a narrated stop).
    tour.holdDwell = false;
    if (tour.dwell?.stop === i) tour.dwell.t = 0;
    if (narration.get(i)) playNarration(i);
    else wantNarration(track.stops.find((x) => x.i === i), 0.5);
  }
  const lit = new Map();
  let fadeTimer = null;

  // --- layout --------------------------------------------------------------------------------
  function fit(stageEl, box, aspect) {
    const W = box.clientWidth;
    const H = box.clientHeight;
    let w = W;
    let h = W / aspect;
    if (h > H) {
      h = H;
      w = H * aspect;
    }
    stageEl.style.width = `${Math.floor(w)}px`;
    stageEl.style.height = `${Math.floor(h)}px`;
    return [Math.floor(w), Math.floor(h)];
  }
  // Drone-led on a screen 900 px wide or more: the street view a triptych (three screens of one panorama).
  let tri = false;
  let triW = 0; // one screen's width (css px) in the triptych
  /** The triptych's side screens: the panorama just shown, hfov to the left and to the right (contiguous). */
  function renderSides(hfov) {
    if (!tri) return;
    prof('sides', () => {
      pano.renderSide($('tri-l'), -hfov);
      pano.renderSide($('tri-r'), hfov);
    });
  }
  function layout() {
    tri = droneLed && !man.inset?.centerOnly && innerWidth >= 900;
    document.body.classList.toggle('triptych', tri); // (not 'tri': that is the side screens' class)
    $('views').dataset.layout = layoutMode();
    $('views').dataset.corner = settings.pipCorner || 'tr';
    $('t-layout').setAttribute('aria-label', `Drone view: ${LAYOUT_LABEL[settings.layout]} (tap for the next)`);
    let w;
    let h;
    if (tri) {
      // Three equal screens across the strip, each its full height.
      const st = $('street');
      w = Math.max(0, Math.floor(st.clientWidth / 3) - 2); // 0 while the player is still hidden
      h = Math.max(0, Math.floor(st.clientHeight));
      for (const id of ['stage', 'tri-l', 'tri-r']) {
        $(id).style.width = `${w}px`;
        $(id).style.height = `${h}px`;
      }
      triW = w;
    } else {
      // The clips' own frame; a tour without clips may take the window's shape, from a square (a phone) to a wide screen.
      const st = $('street');
      const frame = man.hasClips === false && !hasDrone ? Math.max(1, Math.min(2.2, st.clientWidth / (st.clientHeight || 1))) : man.clip.w / man.clip.h;
      [w, h] = fit($('stage'), st, frame);
      triW = 0;
    }
    pano.resize(w, h);
    panoAspect = w && h ? w / h : panoAspect;
    const dh = layoutMode() !== 'off' ? fit($('dstage'), $('drone'), man.drone.w / man.drone.h)[1] : 0;
    if (tri) minimap.layoutPx(Math.round(160 * ($('dstage').clientWidth / 1095)));
    else minimap.layout(droneLed ? dh : h); // drone-led: the minimap is on the drone panel
    const mm = $('minimap');
    mm.hidden = !settings.minimap || !inlay;
    mm.style.bottom = '';
    if (!mm.hidden && mm.parentElement) {
      const [at, stage] = [mm.getBoundingClientRect(), mm.parentElement.getBoundingClientRect()];
      const lift = liftOver(at, $('tcluster').getBoundingClientRect(), stage, at.width < 140 ? 16 : 0);
      if (lift) mm.style.bottom = `${Math.round(stage.bottom - at.bottom + lift)}px`;
    }
    setStepMode(tour, settings.stepMode);
    setStride(tour, settings.strideM);
    $('opt-stride-row').hidden = settings.stepMode !== 'stride';
    $('opt-stride-val').textContent = `${(+settings.strideM).toFixed(2)} m`;
    drone.setCentred(!!settings.centred);
  }
  window.addEventListener('resize', layout);
  window.visualViewport?.addEventListener('resize', layout);
  new ResizeObserver(layout).observe($('views')); // the example's prompt box takes and gives back room
  layout();

  // --- settings panel ------------------------------------------------------------------------
  const bind = (id, key, kind = 'checked') => {
    const el = $(id);
    el[kind] = settings[key];
    el.oninput = () => {
      settings[key] = kind === 'checked' ? el.checked : kind === 'value' && el.type === 'range' ? +el.value : el.value;
      saveSettings();
      layout();
    };
  };
  bind('opt-sway', 'sway');
  bind('opt-sway-amp', 'swayAmp', 'value');
  bind('opt-arm', 'arm');
  bind('opt-arm-amp', 'armAmp', 'value');
  bind('opt-layout', 'layout', 'value');
  bind('opt-minimap', 'minimap');
  bind('opt-vehicle', 'vehicle');
  bind('opt-centred', 'centred');
  bind('opt-trail', 'trail');
  bind('opt-figure', 'figure');
  bind('opt-labels', 'labels');
  bind('opt-vol', 'vol', 'value');
  bind('opt-step', 'stepMode', 'value');
  bind('opt-stride', 'strideM', 'value');
  $('signout').onclick = () => signOutNow().then(() => location.reload());
  const syncPanel = () => {
    $('opt-sway').checked = settings.sway;
    $('opt-arm').checked = settings.arm;
    $('opt-layout').value = settings.layout;
    $('opt-vehicle').checked = settings.vehicle;
    $('opt-centred').checked = settings.centred;
    $('opt-trail').checked = settings.trail;
    $('opt-figure').checked = settings.figure;
    $('opt-labels').checked = settings.labels;
  };

  // --- keys and pointer ----------------------------------------------------------------------
  // Start: a user gesture, so narration may play; a stop at the first pano begins with its dwell.
  let started = false;
  // A tiny silent WAV: playing it from the Start tap unlocks the narration element on iOS.
  const SILENT = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=';
  const startTour = () => {
    if (started) return;
    started = true;
    $('begin').hidden = true;
    if (!narr.src) {
      narr.src = SILENT;
      narr.play().then(() => narr.pause()).catch(() => {});
    }
    begin(tour);
  };
  $('begin').onclick = startTour;
  window.addEventListener('keydown', (e) => {
    if (screen !== 'app') return; // the Library or New tour has the keys
    if (e.target.closest?.('#panel') && e.target.tagName !== 'BUTTON' && e.key !== 'Escape') return;
    const k = e.key;
    if (ambOpen && k === 'Escape') {
      closePlace();
      return;
    }
    // A stop's video window (tour/stopVideos.js stopVideoKey): Y play, F full screen (before Play:
    // play in full screen), [ ] previous / next, E read it instead, Esc leaves full screen, then
    // closes the video; while one plays nothing else moves the tour.
    const vk = stopVideoKey({ ...stopVid.state, playing: card.videoOpen }, k, { fullscreen: card.fullscreen });
    if (vk) {
      e.preventDefault();
      if (e.repeat) return;
      if (vk === 'play') playVideo();
      else if (vk === 'playFull') playVideo(true);
      else if (vk === 'full') card.toggleFullscreen();
      else if (vk === 'exitFull') document.exitFullscreen?.().catch(() => {});
      else if (vk === 'close') closeVideo();
      else if (vk === 'next' || vk === 'prev') { closeVideo(); stopVid[vk](); renderCard(); }
      else if (vk === 'read') readInstead();
      return;
    }
    if (['ArrowUp', 'ArrowDown', ' ', 'PageUp', 'PageDown'].includes(k)) e.preventDefault();
    if (k === '?' || k === 'Escape') {
      $('panel').hidden = k === 'Escape' ? true : !$('panel').hidden;
      return;
    }
    noteInput();
    if (k === 'd' || k === 'D') {
      if (!hasDrone) return;
      settings.layout = nextLayout(settings.layout);
    } else if (k === 'g' || k === 'G') settings.sway = !settings.sway;
    else if (k === 'v' || k === 'V') settings.vehicle = !settings.vehicle;
    else if (k === 'c' || k === 'C') settings.centred = !settings.centred;
    else if (k === 't' || k === 'T') settings.trail = !settings.trail;
    else if (k === 'h' || k === 'H') settings.arm = !settings.arm;
    else {
      if (k === 'Shift') {
        // Run while held (Walk): pressed before or during a held arrow.
        press(tour, 'Shift');
        return;
      }
      if (!started) {
        startTour();
        if (k === 'Enter' || k === ' ') return;
      }
      // , and . : the previous and next stop (the minimap's buttons).
      if (k === ',' || k === '.') {
        if (!e.repeat) navStop(k === ',' ? -1 : 1);
        return;
      }
      if (e.shiftKey && !tour.run) press(tour, 'Shift');
      if (!e.repeat) press(tour, k);
      return;
    }
    saveSettings();
    syncPanel();
    layout();
  });
  window.addEventListener('keyup', (e) => release(tour, e.key));
  window.addEventListener('blur', () => { release(tour, 'ArrowUp'); release(tour, 'ArrowDown'); release(tour, 'Shift'); });
  const stage = $('stage');
  $('credit').addEventListener('pointerdown', (e) => { if ($('credit').href) e.stopPropagation(); }); // a link, not a look around
  // A press on a place label: a click (lifted within LABEL_CLICK_PX) opens its card; moved further, it drags.
  const LABEL_CLICK_PX = 6;
  let labelPress = null;
  const gestures = createGestures();
  const lastGestures = [];
  let lookGestureT = null; // the last drag, pinch or zoom of the street view (the pitch scale's clock)
  const onGestures = (evs) => {
    for (const ev of evs) {
      lastGestures.push(ev.type);
      if (lastGestures.length > 40) lastGestures.shift();
      // Drone-led: a drag or pinch begun on the inset holds the tourer at the photo shown (never a glide to
      // a far stop panorama); with no photo shown there is nothing to drag.
      if (started && droneLed && (ev.type === 'dragstart' || ev.type === 'pinchstart') && !holdForLook()) continue;
      // A drag or pinch of the street view: the pitch scale shows (view/instruments.js).
      if (started && /^(drag|pinch)/.test(ev.type)) lookGestureT = performance.now();
      // Between two panos (a stride leaves you anywhere) a drag glides onto the nearest first and
      // looks around as soon as it arrives (input/controls.js).
      if (started) streetGesture(tour, ev, { w: stage.clientWidth, h: stage.clientHeight });
    }
  };
  // The minimap: a click or tap on its route jumps to the nearest pano there (stopped, facing ahead);
  // it is never also a street-view gesture (a tap there is not a stride).
  const mapEl = $('minimap');
  let mapDown = null;
  mapEl.addEventListener('pointerdown', (e) => {
    e.stopPropagation();
    e.preventDefault();
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    noteInput(e);
    mapDown = { id: e.pointerId, x: e.clientX, y: e.clientY, t: e.timeStamp };
  });
  mapEl.addEventListener('pointerup', (e) => {
    e.stopPropagation();
    const d = mapDown;
    mapDown = null;
    if (!d || d.id !== e.pointerId || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 12 || e.timeStamp - d.t > 800) return;
    const s = minimap.pick(e.clientX, e.clientY);
    if (s == null) return;
    if (!started) startTour();
    jumpTo(tour, s);
  });
  mapEl.addEventListener('pointercancel', () => { mapDown = null; });
  const strip = $('street'); // the street view's screens (the triptych's three, or the one stage)
  strip.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button') || e.target.closest('#minimap') || e.target.closest('#vwin') || (e.pointerType === 'mouse' && e.button !== 0)) return;
    {
      // On a label: held back until it either lifts in place (a click: its card) or moves (a drag, begun
      // from where it was pressed).
      const [lx, ly] = stripPoint(e);
      const hit = labelAt(insetPlaced, lx, ly);
      if (hit) {
        e.preventDefault();
        strip.setPointerCapture?.(e.pointerId);
        labelPress = { id: e.pointerId, i: hit.i, x: e.clientX, y: e.clientY, t: e.timeStamp };
        return;
      }
    }
    noteInput(e);
    strip.setPointerCapture?.(e.pointerId);
    onGestures(gestures.down(e.pointerId, e.clientX, e.clientY, e.timeStamp, { waitDouble: lookedAway(tour) }));
  });
  strip.addEventListener('pointermove', (e) => {
    if (labelPress && e.pointerId === labelPress.id) {
      if (Math.hypot(e.clientX - labelPress.x, e.clientY - labelPress.y) <= LABEL_CLICK_PX) return;
      // Moved off the label: a drag after all, from where it was pressed.
      const p = labelPress;
      labelPress = null;
      noteInput(e);
      onGestures(gestures.down(p.id, p.x, p.y, p.t, { waitDouble: lookedAway(tour) }));
    }
    onGestures(gestures.move(e.pointerId, e.clientX, e.clientY));
  });
  // Event times (not the handler's): a busy frame does not stretch a tap into a hold.
  strip.addEventListener('pointerup', (e) => {
    if (labelPress && e.pointerId === labelPress.id) {
      // Lifted in place: a click on the label opens its card (no tap, no hold: the ride is not toggled).
      const p = labelPress;
      labelPress = null;
      openPlace(p.i);
      return;
    }
    onGestures(gestures.up(e.pointerId, e.clientX, e.clientY, e.timeStamp));
  });
  strip.addEventListener('pointercancel', (e) => {
    if (labelPress && e.pointerId === labelPress.id) {
      labelPress = null;
      return;
    }
    onGestures(gestures.cancel(e.pointerId));
  });
  strip.addEventListener('contextmenu', (e) => e.preventDefault());
  strip.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (droneLed && started && !holdForLook()) return;
    zoomLook(tour, e.deltaY > 0 ? 1.08 : 1 / 1.08);
    if (started) lookGestureT = performance.now();
  }, { passive: false });

  // --- on-screen controls (shown for a coarse pointer, or from the first touch) -------------------
  const touchui = $('touchui');
  let lastInput = performance.now();
  function enableTouch() {
    if (!document.body.classList.contains('touch')) {
      document.body.classList.add('touch');
      layout();
    }
  }
  function noteInput(e) {
    lastInput = performance.now();
    touchui.classList.remove('idle');
    if (e && e.pointerType && e.pointerType !== 'mouse') enableTouch();
  }
  if (window.matchMedia?.('(pointer: coarse)').matches) enableTouch();
  // iOS Safari: its own pinch (gesture*) and double-tap page zoom, which it applies even with
  // user-scalable=no; the views' pinch is ours.
  for (const type of ['gesturestart', 'gesturechange', 'gestureend']) {
    document.addEventListener(type, (e) => e.preventDefault(), { passive: false });
  }
  document.addEventListener('dblclick', (e) => e.preventDefault(), { passive: false });
  window.addEventListener('pointerdown', noteInput, { capture: true });
  const back = $('t-back');
  const backUp = (e) => {
    if (!back.classList.contains('down')) return;
    back.classList.remove('down');
    backButton(tour, false);
    e?.preventDefault();
  };
  back.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    back.setPointerCapture?.(e.pointerId);
    back.classList.add('down');
    if (!started) startTour();
    backButton(tour, true);
  });
  back.addEventListener('pointerup', backUp);
  back.addEventListener('pointercancel', backUp);
  back.addEventListener('lostpointercapture', backUp);
  const tap = (id, fn) => $(id).addEventListener('click', (e) => { e.preventDefault(); fn(); });
  tap('r-slower', () => rideAction(tour, 'slower'));
  tap('r-pause', () => rideAction(tour, 'pause'));
  tap('r-faster', () => rideAction(tour, 'faster'));
  for (const b of document.querySelectorAll('#t-mode .tbtn')) {
    b.addEventListener('click', () => {
      if (!started) startTour();
      if (tour.mode !== b.dataset.mode) setMode(tour, b.dataset.mode);
    });
  }
  tap('t-layout', () => {
    settings.layout = nextLayout(settings.layout);
    saveSettings();
    syncPanel();
    layout();
  });
  tap('t-settings', () => { $('panel').hidden = !$('panel').hidden; });
  tap('panel-close', () => { $('panel').hidden = true; });
  // The minimap's stop controls (⏮ ⏯ ⏭, the owner 2026-11-24): along its bottom edge, wherever the layout puts it.
  const mmctl = $('mmctl');
  const navStop = (dir) => {
    if (!started) startTour();
    noteInput();
    stopNav(tour, dir);
  };
  for (const b of mmctl.querySelectorAll('.mmbtn')) {
    b.addEventListener('pointerdown', (e) => e.stopPropagation());
    b.addEventListener('click', (e) => {
      e.stopPropagation();
      const nav = b.dataset.nav;
      if (nav === 'play') {
        noteInput();
        if (!started) startTour();
        else rideAction(tour, 'pause');
      } else navStop(nav === 'prev' ? -1 : 1);
    });
  }
  let mmKey = '';
  function placeMmctl() {
    const mm = $('minimap');
    const show = !mm.hidden && !mm.closest('[hidden]') && mm.offsetWidth > 0;
    if (mmctl.hidden !== !show) mmctl.hidden = !show;
    if (!show) return;
    if (mmctl.parentElement !== mm.parentElement) mm.after(mmctl);
    const key = `${mm.offsetLeft},${mm.offsetTop},${mm.offsetWidth},${mm.offsetHeight}`;
    if (key !== mmKey) {
      mmKey = key;
      // A phone's small minimap: smaller buttons, so they cover less of it.
      const small = mm.offsetWidth < 140;
      mmctl.classList.toggle('small', small);
      Object.assign(mmctl.style, { left: `${mm.offsetLeft}px`, top: `${mm.offsetTop + mm.offsetHeight - (small ? 15 : 20)}px`, width: `${mm.offsetWidth}px` });
    }
    const prev = stopNavTarget(tour, -1);
    const next = stopNavTarget(tour, 1);
    const [bp, bplay, bn] = mmctl.querySelectorAll('.mmbtn');
    if (bp.disabled !== !prev) bp.disabled = !prev;
    if (bn.disabled !== !next) bn.disabled = !next;
    bplay.classList.toggle('paused', !started || tour.mode !== 'ride' || rideStatus(tour).paused);
  }
  function updateControls(now) {
    placeMmctl();
    document.body.dataset.mode = tour.mode;
    for (const b of document.querySelectorAll('#t-mode .tbtn')) b.classList.toggle('on', b.dataset.mode === tour.mode);
    if (tour.mode === 'ride') {
      const st = rideStatus(tour);
      $('r-pause').classList.toggle('paused', st.paused);
      if ($('r-speed').textContent !== st.label) $('r-speed').textContent = st.label;
    }
    touchui.classList.toggle('idle', now - lastInput > 4000);
  }

  // Picture in picture: drag the drone panel to another corner.
  const droneEl = $('drone');
  let pip = null;
  // A click on an ambient label in the drone view opens its card: a press that lifts within LABEL_CLICK_PX of
  // where it began (one that moves further is not a click).
  let droneLabelPress = null;
  $('dstage').addEventListener('pointerdown', (e) => {
    if (e.target.closest('button') || e.target.closest('#minimap') || e.target.closest('#vwin') || e.target.closest('#street') || e.target.closest('#ambcard')) return;
    const r = $('doverlay').getBoundingClientRect();
    const hit = labelAt(dronePlaced, e.clientX - r.left, e.clientY - r.top);
    droneLabelPress = hit ? { id: e.pointerId, i: hit.i, x: e.clientX, y: e.clientY } : null;
  }, true);
  $('dstage').addEventListener('pointerup', (e) => {
    const p = droneLabelPress;
    droneLabelPress = null;
    if (!p || p.id !== e.pointerId || Math.hypot(e.clientX - p.x, e.clientY - p.y) > LABEL_CLICK_PX) return;
    e.preventDefault();
    e.stopPropagation();
    openPlace(p.i);
  }, true);
  $('dstage').addEventListener('pointercancel', () => { droneLabelPress = null; }, true);
  droneEl.addEventListener('pointerdown', (e) => {
    if (layoutMode() !== 'pip') return;
    e.preventDefault();
    droneEl.setPointerCapture?.(e.pointerId);
    pip = { id: e.pointerId, x: e.clientX, y: e.clientY };
    droneEl.classList.add('dragging');
  });
  droneEl.addEventListener('pointermove', (e) => {
    if (!pip || e.pointerId !== pip.id) return;
    droneEl.style.transform = `translate(${e.clientX - pip.x}px, ${e.clientY - pip.y}px)`;
  });
  const pipDrop = (e) => {
    if (!pip || e.pointerId !== pip.id) return;
    const r = droneEl.getBoundingClientRect();
    const cx = (r.left + r.right) / 2;
    const cy = (r.top + r.bottom) / 2;
    const moved = Math.hypot(e.clientX - pip.x, e.clientY - pip.y) > 10;
    pip = null;
    droneEl.classList.remove('dragging');
    droneEl.style.transform = '';
    if (!moved) return;
    settings.pipCorner = `${cy < innerHeight / 2 ? 't' : 'b'}${cx < innerWidth / 2 ? 'l' : 'r'}`;
    saveSettings();
    layout();
  };
  droneEl.addEventListener('pointerup', pipDrop);
  droneEl.addEventListener('pointercancel', pipDrop);

  // --- events ----------------------------------------------------------------------------------
  function onEvent(ev, now) {
    if (ev.type === 'jump') drone.resync?.();
    if (ev.type === 'jump' && !ev.photo) photoHeld = null;
    if (ev.type === 'stopArrive') {
      lit.set(ev.stop, now);
      const here = track.stops.find((x) => x.i === ev.stop);
      if (here?.title) $('nowat').textContent = `Now at: ${here.title}`;
      // A stop with a default video: its card, and the narration waits for "Read it instead".
      if (stopVid.arrive(track.stops.find((x) => x.i === ev.stop))) {
        tour.holdDwell = true; // the stop holds (Ride too) until the person acts
        renderCard();
        return;
      }
      tour.holdDwell = false;
      renderCard();
      if (narration.get(ev.stop)) playNarration(ev.stop);
      else wantNarration(track.stops.find((x) => x.i === ev.stop), 0.5);
    } else if (ev.type === 'stopLeave') {
      tour.holdDwell = false;
      if (stopVid.state.stop === ev.stop) {
        closeVideo(false);
        stopVid.leave();
        renderCard();
      }
      if (narr.dataset.stop === String(ev.stop) && !narr.paused) {
        let n = 0;
        clearInterval(fadeTimer);
        fadeTimer = setInterval(() => {
          n += 1;
          narr.volume = Math.max(0, narr.volume - 0.08);
          if (narr.volume <= 0.01 || n >= 25) { narr.pause(); clearInterval(fadeTimer); }
        }, 40);
      }
    }
  }

  // The status line stays clear of the top bar (Library / New tour / Player): its width ends short of the
  // bar, the next-stop part dropping to a second line as a whole; where the bar leaves it under
  // HUD_MIN_W beside it (a phone), it moves below the bar instead.
  const HUD_TITLE_MAX = 36;
  // Each "·" piece kept whole when the line wraps ("2.4 km", not "2.4 / km").
  const hudPieces = (line) => line.split(' · ').map((x) => `<span class="nw">${escapeHtml(x)}</span>`).join(' · ');
  const HUD_MIN_W = 200;
  let hudFit = '';
  let hudNaturalTop = 0;
  let hudLayoutKey = '';
  function fitHud() {
    const hud = $('hud');
    const nav = $('nav');
    const host = hud.offsetParent;
    if (!host) return;
    // Only when the layout changes (the window, the layout, the bar shown or not): not every frame.
    const lk = `${innerWidth}x${innerHeight}|${layoutMode()}|${nav?.hidden}|${document.body.className}|${host.id}`;
    if (lk === hudLayoutKey) return;
    hudLayoutKey = lk;
    let maxW = '';
    let top = '';
    if (nav && !nav.hidden && getComputedStyle(nav).display !== 'none') {
      const n = nav.getBoundingClientRect();
      const hr = host.getBoundingClientRect();
      const left = hr.left + hud.offsetLeft;
      // Its own top (the stylesheet's), not one set here before: measured with the inline top cleared.
      if (hud.style.top) {
        hud.style.top = '';
        hudNaturalTop = parseFloat(getComputedStyle(hud).top || '0');
        hud.style.top = hudFit.split('|')[1] || '';
      } else hudNaturalTop = parseFloat(getComputedStyle(hud).top || '0');
      const hudTop = hr.top + hudNaturalTop;
      if (n.bottom > hudTop - 2 && n.left > left) {
        const room = n.left - left - 8;
        if (room >= HUD_MIN_W) maxW = `${Math.floor(room)}px`;
        else top = `${Math.ceil(n.bottom - hr.top + 6)}px`;
      } else if (n.bottom > hudTop - 2 && n.left <= left) top = `${Math.ceil(n.bottom - hr.top + 6)}px`;
    }
    const key = `${maxW}|${top}`;
    if (key === hudFit) return;
    hudFit = key;
    hud.style.maxWidth = maxW;
    hud.style.top = top;
  }
  // --- frame loop ------------------------------------------------------------------------------
  const centerOf = (k) => track.panos[k].centerHeading || 0;
  // Pano textures by size: 'lo' (panos-lo/, small: what a ride falls back on) and 'hi' (the full one).
  const pkey = (k, size) => `${k}:${size}`;
  const hasLo = track.panos.some((p) => p.lo);
  const panoFile = (k, size) => (size === 'lo' ? track.panos[k].lo : track.panos[k].file);
  const clipPath = (i, d) => (d > 0 ? track.steps[i].clip : track.steps[i].rev);
  let lastPlan = null;
  /** Load what the rider will need next (tour/preload.js): clips and panos by travel time. */
  function playNarration(i) {
    const u = narration.get(i);
    if (!u) return;
    clearInterval(fadeTimer);
    narr.dataset.stop = String(i);
    if (narr.src !== u) narr.src = u;
    narr.volume = settings.vol;
    narr.currentTime = 0;
    narr.play().catch(() => {});
  }
  function preload(v) {
    const dir = v.dir ?? tour.lastDir ?? 1;
    const speed = tour.mode === 'ride' ? Math.abs(tour.v) : Math.abs(tour.speed || 0);
    const stop = track.stopAhead(tour.s, dir);
    if (stop && Math.abs(stop.panoS - tour.s) < NARR_AHEAD_M) wantNarration(stop);
    const plan = preloadPlan(track, { s: tour.s, v: speed, dir, loadS: clips.stats.loadS, slots: 2, stopK: stop ? stop.viewK : null, stopS: stop ? stop.panoS : null });
    lastPlan = plan;
    // Clips already held for the steps from here through the window stay (a ready clip is never
    // thrown away), then the plan's. New clip loads wait while any pano through the window has no
    // texture yet: the fallback that keeps the street view on s (a few dozen KB each) loads first.
    const want = [];
    const i0 = track.locate(tour.s).i;
    for (let j = i0; j >= 0 && j < track.steps.length; j += dir) {
      const st = track.steps[j];
      if ((dir > 0 && st.s0 > plan.reach) || (dir < 0 && st.s1 < plan.reach)) break;
      const u = url(clipPath(j, dir));
      if (u && clips.has(u)) want.push(u);
    }
    for (const c of plan.clips) want.push(url(clipPath(c.i, c.dir)));
    const panoReady = (k) => k == null || pano.ready(pkey(k, 'lo')) || pano.ready(pkey(k, 'hi'));
    clips.sync(want, { load: plan.panos.every(panoReady) });
    const list = [];
    const add = (k, size) => {
      const f = panoFile(k, size);
      if (f) list.push({ key: pkey(k, size), url: url(f), size });
    };
    const near = plan.panos[0];
    if (hasLo) add(near, 'lo');
    if (!hasLo || plan.hi.includes(near)) add(near, 'hi');
    for (const k of plan.panos.slice(1)) add(k, hasLo ? 'lo' : 'hi');
    for (const k of plan.hi.slice(1)) add(k, 'hi');
    if (droneLed) {
      // The inset's panoramas: the one at s and those the next switches land on (small ones while
      // moving; the full one at a crawl or standing), first while between stops.
      const ins = [];
      const js = insetWants(insetIx, tour.s, dir, speed);
      js.forEach((j, n) => {
        const lo = ifile(j, 'lo');
        if (lo) ins.push({ key: ikey(j, 'lo'), url: url(lo), size: 'lo' });
        if ((!lo || (n === 0 && speed < 3)) && ifile(j, 'hi')) ins.push({ key: ikey(j, 'hi'), url: url(ifile(j, 'hi')), size: 'hi' });
      });
      if (v.kind === 'far' || v.kind === 'cut') list.unshift(...ins);
      else list.push(...ins);
    }
    pano.want(list);
  }
  let last = performance.now();
  let lastView = null;
  let shownPano = null; // {k, size, exact} when the street view shows a pano
  let photoHeld = null; // drone-led: {j, base} the inset photo held to look around (tour.insetHold)
  /**
   * Drone-led, a look begun on the inset: true when it may go on. Standing at a panorama already (a stop's
   * own, a held photo): as before. Showing an inset photo: the ride pauses and the tourer is put where that
   * photo was taken (holdAtPhoto), the look starting from the view shown. Nothing shown: false.
   */
  function holdForLook() {
    if (tour.insetHold || lastView?.kind === 'pano') return true;
    if (!insetShown || insetOff) return false;
    const e = insetIx.entries[insetShown.j];
    const dir = lastView?.dir ?? 1;
    const base = insetYaw(e, dir);
    tour.look.yaw = 0;
    tour.look.pitch = 0;
    tour.look.fov = 80;
    photoHeld = { j: insetShown.j, base };
    holdAtPhoto(tour, photoS(e, tour.s), { id: e.id ?? `j${insetShown.j}`, limits: photoLimits(e, base) });
    return true;
  }
  let lastGaitHz = null; // the steady gait's cycles a second now (checks)
  let vehicleFade = 0;
  const fps = { n: 0, t0: performance.now(), value: 0 };
  const profile = {};
  const prof = (name, fn) => {
    const a = performance.now();
    const r = fn();
    const e = profile[name] || (profile[name] = { ms: 0, n: 0, max: 0 });
    const d = performance.now() - a;
    e.ms += d;
    e.n += 1;
    e.max = Math.max(e.max, d);
    return r;
  };
  // Checks (?check=1, scripts/ride-sync.mjs): the tour's clock is simulated, advanced by the
  // harness (__vtour.advance(seconds), at most 0.5 s a frame), and frames are drawn at most 10 a
  // second, so a whole-route check costs a minute or two of a headless browser, not real time.
  const CHECK = new URLSearchParams(location.search).has('check');
  const checkClock = { pending: 0, simT: 0 };
  let lastDrawn = 0;
  let away = false;
  function frame(now) {
    try {
      // Away (the Library or New tour on screen): nothing drawn, the videos and narration paused.
      if (screen !== 'app') {
        if (!away) {
          away = true;
          closeVideo(false);
          release(tour, 'ArrowUp');
          release(tour, 'ArrowDown');
          release(tour, 'Shift');
          clips.hide();
          dvideo.pause();
          narr.pause();
        }
        last = now;
      } else if (!CHECK || now - lastDrawn >= 100) {
        away = false;
        lastDrawn = now;
        frameBody(now);
      }
    } catch (e) {
      console.error(e);
    }
    requestAnimationFrame(frame);
  }
  function frameBody(now) {
    fps.n += 1;
    if (now - fps.t0 > 1000) {
      fps.value = (fps.n * 1000) / (now - fps.t0);
      fps.n = 0;
      fps.t0 = now;
    }
    // The frame's real time: the tour integrates it (up to 1 s a frame, a longer gap catching up across a
    // far step: tour/controller.js update); the view's own easing takes at most 1 s of it.
    let elapsed = Math.max(0, (now - last) / 1000);
    let dt = Math.min(1, elapsed);
    last = now;
    if (CHECK) {
      dt = Math.min(0.5, checkClock.pending);
      elapsed = dt;
      checkClock.pending -= dt;
      checkClock.simT += dt;
    }
    if (card.videoOpen) {
      dt = 0; // a stop's video playing: the tour, its dwell and the drone hold still
      elapsed = 0;
    }
    onGestures(gestures.tick(now));
    for (const ev of update(tour, Math.min(elapsed, 600))) onEvent(ev, now);
    watchStopCard();
    pumpTaps(tour);
    const gm = gaitMotion(tour);
    lastGaitHz = gm?.cycleHz ?? null;
    stepGait(gait, dt, gm);
    let v = view(tour);
    // Held at a stop away from its panorama (a drone-led stop at its own s, the panorama tens or hundreds
    // of metres off): the street view shows that panorama all the same, framed on the stop (the best view
    // there is), without moving the tour to it.
    if (tour.dwell) {
      const hst = track.stops.find((x) => x.i === tour.dwell.stop);
      if (hst && hst.viewK != null && Math.abs(hst.viewS - tour.s) > 0.05) {
        v = { kind: 'pano', k: hst.viewK, yaw: (track.panos[hst.viewK].heading + tour.look.yaw + 360) % 360, pitch: tour.look.pitch, fov: tour.look.fov, held: true };
      }
    }
    lastView = v;
    // Street view: a pano while standing, the step's clip while moving. It always follows s: when the
    // step's clip is not playable yet, the pano nearest to s that has loaded (facing along the road),
    // and clips again from the first step whose clip is ready.
    prof('preload', () => preload(v));
    let clipShown = false;
    // Drone-led, between stops (a far step, or a step without a clip): the inset (tour/inset.js).
    const insetOn = droneLed && (v.kind === 'far' || v.kind === 'cut');
    if (v.kind === 'clip') {
      // The slice of the step's clip for where s is (the reversed clip walking back), at the speed
      // s is moving; standing between two panos holds the frame.
      const u = url(clipPath(v.i, v.dir));
      if (u) clipShown = prof('clips', () => clips.drive(u, v.time, v.rate));
    }
    // At speed (the inset changing panorama up to 3 times a second) a short crossfade keeps each one readable.
    pano.setFadeMs(Math.abs(tour.v) > INSET_FAST_MPS ? 90 : FADE_MS);
    if (!tour.insetHold) photoHeld = null;
    if (!clipShown && insetOn) {
      clips.hide();
      // Held at a photo to look around it (a drag began on the inset): that photo, turned by the look.
      const held = photoHeld && insetIx.entries[photoHeld.j] ? { j: photoHeld.j, d: 0 } : null;
      const ip = held || insetPicker.pick(tour.s, Math.abs(tour.v), now, insetReady);
      if (ip) {
        const e = insetIx.entries[ip.j];
        const size = pano.ready(ikey(ip.j, 'hi')) && (Math.abs(tour.v) < 3 || !pano.ready(ikey(ip.j, 'lo'))) ? 'hi' : 'lo';
        const yaw = held ? (photoHeld.base + tour.look.yaw + 360) % 360 : insetYaw(e, v.dir);
        const lp = held ? tour.look.pitch : 0;
        const lf = held ? tour.look.fov : 80;
        insetShown = { j: ip.j, d: ip.d, size };
        shownPano = e.k != null ? { k: e.k, size, exact: true } : null;
        // Its bearing to a place means something only when its north is known.
        streetLook = e.headingTrusted === false ? null : { yaw, pitch: 0, fov: 80, heading: null };
        prof('pano', () => pano.show(ikey(ip.j, size), yaw, lp, lf, +e.centerHeading || 0));
        renderSides(lf);
        streetView = lookOf(e, yaw, lp, lf, e.headingTrusted !== false);
      } else {
        // No panorama within INSET_MAX_M: the inset fades out (never a stale panorama, never a map).
        insetShown = null;
        shownPano = null;
        streetLook = null;
        streetView = null;
      }
    } else if (!clipShown) {
      clips.hide();
      let wantK;
      let yaw = null;
      let pitch = 0;
      let fov = 80;
      if (v.kind === 'pano') ({ k: wantK, yaw, pitch, fov } = v);
      else if (v.kind === 'far') wantK = v.near ?? (v.dir > 0 ? track.steps[v.i].b : track.steps[v.i].a);
      else {
        // A cut (no clip) or a clip not ready: the nearer pano.
        const st = track.steps[v.i];
        wantK = v.f < 0.5 ? st.a : st.b;
      }
      const pick = pickPano(track, tour.s, (k, size) => pano.ready(pkey(k, size)), wantK);
      const k = pick ? pick.k : wantK;
      // Moving: face along the road (the shown pano's forward heading); standing: the look's compass yaw.
      if (v.kind !== 'pano') yaw = (track.panos[k].heading + (v.kind === 'far' && v.dir < 0 ? 180 : 0)) % 360;
      shownPano = pick;
      streetLook = { yaw, pitch, fov, heading: v.kind === 'pano' ? track.panos[v.k].heading : null };
      prof('pano', () => pano.show(pick ? pkey(pick.k, pick.size) : null, yaw, pitch, fov, centerOf(k)));
      renderSides(fov);
      streetView = pick ? lookOf(track.panos[pick.k], yaw, pitch, fov, track.headingTrusted(pick.k)) : null;
    } else {
      shownPano = null;
      // A clip faces along the road (its step's forward heading; walking back, the other way).
      const st = track.steps[v.i];
      streetLook = { yaw: (track.panos[st.a].heading + (v.dir < 0 ? 180 : 0)) % 360, pitch: 0, fov: 80, heading: null };
      const here = track.latLonAt(tour.s);
      streetView = { id: `clip${v.i}`, lat: here.lat, lon: here.lon, s: tour.s, yaw: streetLook.yaw, pitch: 0, hfov: 80, trusted: true };
    }
    if (!insetOn) {
      insetShown = null;
      insetPicker.reset();
    }
    if (insetOn && !insetShown !== insetOff) {
      insetOff = !insetShown;
      $('street').classList.toggle('inset-off', insetOff);
    } else if (!insetOn && insetOff) {
      insetOff = false;
      $('street').classList.remove('inset-off');
    }
    // Gait: sway the street view, swing the arm.
    const scale = $('stage').clientHeight / 1080;
    const o = gaitOffsets(gait, settings.sway ? settings.swayAmp : 0, settings.arm ? settings.armAmp : 0);
    $('shake').style.transform = gait.amp > 0.001 && settings.sway
      ? `translate(${(o.dx * scale).toFixed(2)}px, ${(o.dy * scale).toFixed(2)}px) rotate(${o.roll.toFixed(3)}deg) scale(1.025)`
      : '';
    // The tram cab's pillars frame a single view; across the triptych's three screens they would cut the sweep.
    vehicleFade += ((tour.mode === 'ride' && settings.vehicle && !tri ? 1 : 0) - vehicleFade) * Math.min(1, dt * 4);
    prof('arm', () => drawArm($('arm'), o.arm, tour.mode === 'walk' && settings.arm ? o.armVisible : 0, 16 * Math.max(0.2, settings.armAmp), vehicleFade));
    // Overlays.
    const latlon = track.latLonAt(tour.s);
    const ss = syncState(tour);
    const active = tour.dwell ? tour.dwell.stop : null;
    const near = track.stopAhead(tour.s, 1);
    const approaching = near && near.panoS - tour.s < 40 && near.panoS - tour.s >= 0 ? near.i : null;
    if (settings.minimap && inlay) prof('minimap', () => minimap.draw(tour.s, latlon, lit, active ?? approaching, now));
    if (layoutMode() !== 'off' && droneSrc && !card.videoOpen) {
      watchDrone(now, ss);
      stepFilms(now, ss);
      const moving = v.kind !== 'pano' && !v.still;
      // Paused riding (not a stop's dwell): the film holds at once; moving, its own rate from the speed
      // (the film seconds a metre here, at the speed ridden) so a resume plays at once at the right rate.
      const held = droneLed && tour.mode === 'ride' && tour.paused && !tour.dwell;
      const rateHint = !held && !tour.dwell && Math.abs(tour.v) > 0.01
        ? Math.abs(film.map.toFilm(sync.droneTime(ss.s + Math.sign(tour.v), null, 0)) - film.map.toFilm(sync.droneTime(ss.s, null, 0))) * Math.abs(tour.v) : null;
      prof('droneUpdate', () => drone.update({ ...ss, moving, forward: v.dir > 0, held, rateHint }, dt, now));
      prof('droneDraw', () => drone.draw(tour.s, latlon, tour.mode,
        { trail: !!settings.trail, swing: legSwing(gait), dir: moving ? v.dir : 0, figure: !!settings.figure, paint: paintDroneLabels,
          look: streetView && !insetOff ? { ...streetView, vfov: vfovOf(streetView.hfov, panoAspect), snap: v.kind === 'pano' || !!tour.insetHold, sweep: tri } : null }));
    } else if (!dvideo.paused) dvideo.pause();
    prof('instruments', () => drawInstruments(now));
    // The inset's labels after the drone view's: it labels a subset of those (insetGate).
    prof('labels', paintInsetLabels);
    placeVideo();
    const label = $('stoplabel');
    const stopI = active ?? approaching;
    label.hidden = stopI == null || stopVid.state.open; // the video card names the stop itself
    $('stoptext').hidden = label.hidden;
    // The stop's name in the viewer's language, its original after it (lighter) when it differs.
    if (stopI != null && label.dataset.stop !== String(stopI)) {
      setTitle(label, track.stops[stopI]);
      // A stop with words to read instead of a narration (tools/open_tour.py).
      if (track.stops[stopI].text) label.append(Object.assign(document.createElement('p'), { className: 'sl-text', textContent: track.stops[stopI].text }));
      $('stoptext').textContent = track.stops[stopI].text || ''; // the same under the picture, on a phone held upright (style.css)
      label.dataset.stop = String(stopI);
    }
    const pk = shownPano ? shownPano.k : v.kind === 'pano' ? v.k : track.panos[track.nearestPano(tour.s)].i;
    // Google's credit, or a Mapillary photo's own (the inset's panorama between stops; none while it is off).
    const shot = insetOn ? (insetShown ? insetIx.entries[insetShown.j] : null) : track.panos[pk];
    $('credit').textContent = creditLine(shot, { clip: !insetOn && v.kind === 'clip' });
    if (shot?.url) $('credit').href = shot.url;
    else $('credit').removeAttribute('href');
    const pct = Math.round((100 * (tour.s - track.sMin)) / (track.sMax - track.sMin));
    // A foot spur (out to a stop off the road and back, walked): the HUD says so (titles are text, escaped).
    const spurHud = escapeHtml(spurLine(track, tour.s, Math.sign(tour.v) || v.dir || 1));
    // On a foot spur at its walking pace: says so; once a speed is asked there, that speed.
    const spdText = spurPaced(tour) ? 'walking pace' : speedText(rideEntry(tour));
    // On a phone nothing else says how to go: until the first steps are taken, the line says it.
    const firstSteps = tour.mode === 'walk' && COARSE && tour.s - track.sMin < 5;
    $('hud').innerHTML = firstSteps
      ? '<b>Tap</b> to step · <b>hold</b> to walk'
      : tour.mode === 'walk'
      ? `<b>Walk</b> · ${tour.stepMode === 'stride' ? `stride ${tour.strideM.toFixed(2)} m · ` : 'pano to pano · '}${running(tour) ? `<b>run</b> ${+movePace(tour).toFixed(2)}` : `pace ${+walkPace(tour).toFixed(2)}`} m/s · ${pct}%<span class="keyhint"><br>↑ ↓ ${tour.stepMode === 'stride' ? 'stride (hold to walk)' : 'step'} · +/− pace · Shift run · M ride · ? help</span>`
      : droneLed
        ? `<b>Ride</b> · ${tour.paused || tour.dwell ? `paused (${spdText})` : spdText} · <span class="hud-stop">${spurHud || hudPieces(nextStopLine(track, tour.s, Math.sign(tour.v) || v.dir || 1, tour.v, rideSpeed(tour), { held: heldStopOf(), maxTitle: innerWidth < 600 ? 24 : HUD_TITLE_MAX }))}</span><span class="keyhint"><br>+ − speed · space pause · ? help</span>`
        : `<b>Ride</b> · ${tour.paused || tour.dwell ? `paused (${spdText})` : spdText} · ${spurHud || `${pct}%`}<span class="keyhint"><br>+ − speed · space pause · M walk · ? help</span>`;
    fitHud();
    $('stage').classList.toggle('lookable', canLook(tour));
    updateControls(now);
  }
  window.__vtour = { instruments: () => instrState, tour, track, man, sync, settings, view: () => lastView, get gaitHz() { return lastGaitHz; }, local: localMode(), fps, droneTrack, stats: { clips: clips.stats, drone: drone.stats }, profile, get figure() { return figureShown(); }, gestures: lastGestures, narr, pano, clips, urls, minimap, net, droneWatch, plan: () => lastPlan, droneLed, // Checks: the inset's list, and another in its place (droneled-check's stretch without panoramas).
    insetList: () => insetIx.entries,
    // Checks: ride at a named speed (tour/speeds.js key), forward.
    labels: () => ({ loaded: !!ambIx, n: ambIx?.n ?? 0, tri, triW, drone: dronePlaced.map((p) => ({ id: ambIx.place(p.i).id, title: p.title, x: Math.round(p.x), y: Math.round(p.y), box: p.box, accent: p.accent })),
      inset: insetPlaced.map((p) => ({ id: ambIx.place(p.i).id, title: p.title, x: Math.round(p.x), y: Math.round(p.y), box: p.box, accent: p.accent })),
      card: ambOpen ? { id: ambIx.place(ambOpen.i).id, title: $('ambcard').querySelector('.ac-title').textContent, links: [...$('ambcard').querySelectorAll('.ac-links a')].map((a) => ({ label: a.textContent, href: a.href, target: a.target, rel: a.rel })),
        note: $('ambcard').querySelector('.ac-note').textContent, also: $('ambcard').querySelector('.ac-also').textContent } : null }),
    labelDebug: () => droneLabelDebug,
    setAmbient: (a, v) => { ambIx = ambientIndex(a, v); return ambIx.n; },
    openPlace: (id) => { for (let i = 0; i < (ambIx?.n || 0); i += 1) if (ambIx.place(i)?.id === id) return openPlace(i), true; return false; },
    setSpeed: (key) => { const i = ladderIdx(tour.ladder, key, 1); if (i >= 0) tour.rideIdx = i; return i >= 0; }, setInsetList: (list) => { insetIx = insetIndex(list); insetPicker = createInsetPicker(insetIx); insetSource = 'check'; },
    inset: () => ({ on: !!insetShown, off: insetOff, source: insetSource, entries: insetIx.entries.length, j: insetShown?.j ?? null, d: insetShown ? +insetShown.d.toFixed(1) : null,
    id: insetShown ? insetIx.entries[insetShown.j].id ?? null : null, size: insetShown?.size ?? null, credit: $('credit').textContent, stats: { ...insetPicker.stats } }), stopVideos: () => ({ ...stopVid.state, videoOpen: card.videoOpen, fullscreen: card.fullscreen, place: { ...placeStats } }), jump: (s) => jumpTo(tour, s),
    droneStats: () => ({ seeks: drone.stats.seeks || 0, seeksOutside: drone.stats.seeksOutside || 0, nudges: drone.stats.nudges || 0, stallReseeks: drone.stats.stallReseeks || 0, flashes: drone.stats.flashes || 0, rate: +(drone.stats.rate ?? 0).toFixed(2),
      errS: +(drone.stats.err ?? 0).toFixed(2), detaches: droneWatch.detaches, resumes: droneWatch.resumes,
      detached: droneWatch.detached, rs: dvideo.readyState, mse: droneSrc ? droneSrc.snapshot() : null,
      film: film.key, pendingFilm: pendingFilm?.key ?? null, films: [...films.keys()], filmSwitches: filmStats.switches, filmAborted: filmStats.aborted, lastSwitch: filmStats.last,
      speed: rideEntry(tour).key, speeds: tour.ladder.filter((x) => x.v > 0).map((x) => x.key) }),
    check: CHECK ? { advance: (sec) => { checkClock.pending += sec; }, get pending() { return checkClock.pending; }, get simT() { return checkClock.simT; } } : null, shownPano: () => shownPano };
  requestAnimationFrame(frame);
}

boot();
