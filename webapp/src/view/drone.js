// The drone panel: the MSFS bird's-eye film kept on the player's place (tour/sync.js), with the tourer
// standing on its ground point (a little walking person, or a little tram in Ride; view/figure.js)
// drawn from the shown frame's own camera pose, the route trail behind it as an option (off by
// default), and an optional digital crop that keeps the tourer centred. The film is replaceable: a
// chase-camera film with its own track drops in through the manifest's drone entry.
// Forward motion and stops play the film at the rate that keeps up: the place's own rate plus a term
// that closes the error over RATE_CLOSE_S, so it is followed by playbackRate, not by seeks. A seek is
// a new range request on the storage host's one shared connection (2026-11-12: 246 seeks in two
// minutes of Shift-run starved it and froze the street view), so the film seeks only on a real jump
// (an error past SEEK_JUMP_S, or resync() after a minimap jump), at most once every SEEK_GAP_MS.
// Standing or going backwards holds it, seeking only past HOLD_SEEK_S of error: about once a second
// inside what is buffered (no request), every SEEK_GAP_MS outside it.

import { projectPoint } from '../tour/project.js';
import { cameraOffset, drawFigure, offsetLatLon, routeAt, routeHeading } from './figure.js';
import { FLASH_GAP_MS, bearingOf, flashAlpha, smoothYaw } from './frustum.js';
import { GROUND_R, GROUND_R_NARROW, NARROW_PX, bandAlphaStep, bandOf, clampCentre, drawGroundCompass, ellipseHalf, groundAxes, headingText, smoothAxes } from './instruments.js';

const TRAIL_BACK_M = 220;
export const RATE_CLOSE_S = 2.5;
export const SEEK_JUMP_S = 6;
export const SEEK_GAP_MS = 4000;
export const HOLD_SEEK_S = 1.5;
export const HOLD_AFTER_MS = 1000; // no forward progress this long: the tourer has stopped

/**
 * The film's playbackRate for the place's rate, the error (target - currentTime, seconds) and a slow
 * correction (bias) that takes out a steady error the place's rate estimate leaves.
 */
export const followRate = (placeRate, err, bias = 0) => Math.max(0.0625, Math.min(16, placeRate + bias + err / RATE_CLOSE_S));
export const BIAS_S = 10; // the steady error is taken out over about this long
export const BIAS_MAX = 2;
/** Whether film time t is in the element's buffered ranges. */
export function inBuffered(buf, t) {
  for (let i = 0; i < (buf?.length || 0); i += 1) if (t >= buf.start(i) && t <= buf.end(i)) return true;
  return false;
}
// A seek landing this little before a buffered range lands on the range's start (a few frames; not
// seen). 2026-11-19, Kardamyli: a jump back seeked to 71.92 with the buffer starting at 72.00 (a segment
// boundary); the segment holding 71.92 was aborted as the tour rode on, and the seek waited forever.
export const NUDGE_S = 0.15;
/** Where a seek to film time t lands: t when buffered; a buffered range's start within NUDGE_S after t; else t. */
export function seekLanding(buf, t, nudge = NUDGE_S) {
  if (inBuffered(buf, t)) return t;
  for (let i = 0; i < (buf?.length || 0); i += 1) {
    const a = buf.start(i);
    if (a > t && a - t <= nudge) return a;
  }
  return t;
}
// The watchdog: the film with no frame to show (readyState below 2: a seek parked where nothing is
// buffered) this long seeks again, to where the tour is now.
export const STALL_RESEEK_MS = 1000;

// MSFS's own ground along the route (compass option A, the owner 2026-11-24; worker2's engine/simground.py):
// manifest.ground names ground-<v>.json {format 'vtour-sim-ground/1', stepM, dzM: [...] (null: no reading)},
// dz = MSFS's ground minus the route ground (track.json's, ellipsoid). The film is MSFS's: points on its
// ground (the compass, the tourer, the trail, a stop's anchor) sit at the route ground + dz.
export const SIM_GROUND_FORMAT = 'vtour-sim-ground/1';

/** Whether a ground file's document is one the player can use. */
export function simGroundOk(doc) {
  return !!doc && doc.format === SIM_GROUND_FORMAT && Array.isArray(doc.dzM) && doc.dzM.length > 0
    && Number.isFinite(+doc.stepM) && +doc.stepM > 0;
}

/**
 * dz at route s: dzM linearly interpolated at s / stepM, a null (or non-number) reading as 0, the end values
 * held beyond either end; 0 without a usable file.
 */
export function simDzAt(doc, s) {
  if (!simGroundOk(doc) || !Number.isFinite(s)) return 0;
  const a = doc.dzM;
  const v = (i) => (Number.isFinite(a[i]) ? a[i] : 0);
  const k = s / +doc.stepM;
  if (k <= 0) return v(0);
  if (k >= a.length - 1) return v(a.length - 1);
  const i = Math.floor(k);
  const f = k - i;
  return v(i) + (v(i + 1) - v(i)) * f;
}

export function createDronePanel(video, canvas, { sync, route, hfov }) {
  const ctx = canvas.getContext('2d');
  let lastTarget = null;
  let rateEma = 1;
  let lastSeek = 0;
  let frameT = 0;
  let centred = false;
  let cx = 0.5;
  let cy = 0.5;
  let facing = 1; // the way the tourer last moved along the route (it keeps facing it standing)

  // The film shown: its <video> and its clock against the base film's (tour/films.js; identity for the
  // base film). A speed switch hands the panel another film already at the place (setFilm).
  let map = { toFilm: (t) => t, toBase: (t) => t };
  let filmKey = 'base';
  const watched = new WeakSet();
  function watchFrames(v) {
    if (watched.has(v) || !('requestVideoFrameCallback' in HTMLVideoElement.prototype) || !v.requestVideoFrameCallback) return;
    watched.add(v);
    const onFrame = (_now, meta) => {
      if (v === video) frameT = meta.mediaTime;
      v.requestVideoFrameCallback(onFrame);
    };
    v.requestVideoFrameCallback(onFrame);
  }
  watchFrames(video);

  const stats = { seeks: 0, seeksOutside: 0, nudges: 0, stallReseeks: 0, flashes: 0 };
  let terrain = null; // the package's terrain grid (setTerrain; kept for what may lie on it)
  let simGround = null; // MSFS's ground along the route (setGround): dz over the route ground
  const dzAt = (s) => simDzAt(simGround, s);
  const groundAt = (s) => routeAt(route, s).g + dzAt(s); // the film's ground under route s
  let lastShutter = null; // the panorama the band last came from, and when it last flashed
  let flashT0 = null;
  let bandYaw = null; // the ground compass's band: its smoothed centre bearing, one screen's hfov, the
  let bandHf = 80; // triptych's three screens or one, its strength (eased in and out), and when last drawn
  let bandSweep = false;
  let bandA = null;
  let coneT = null;
  let gAxes = null; // the ground compass's shape on screen, eased ({E, N}: view/instruments.js groundAxes)
  let instr = null; // the ground compass's state for the frame last drawn (instruments())
  let stallSince = null;
  let force = false; // resync(): the next seek may come at once
  let lastPose = null; // the last drawn frame's pose and crop (placePoint)
  let lastForward = -Infinity;
  let bias = 0;
  function seek(t, now, minGapMs, stalled = false) {
    // A seek under way is left to finish, unless the watchdog finds it stalled.
    if (video.seeking && !stalled) return;
    if (!force && !stalled && now - lastSeek < minGapMs) return;
    force = false;
    lastSeek = now;
    bias = 0;
    stats.seeks += 1;
    const land = seekLanding(video.buffered, t);
    if (land !== t) stats.nudges += 1;
    if (!inBuffered(video.buffered, land)) stats.seeksOutside += 1;
    video.currentTime = land;
  }

  return {
    /** st: {s, stop, dwellT, forward (moving forward), moving}; dt wall seconds. */
    update(st, dt, now) {
      if (video.readyState < 1) return;
      const target = map.toFilm(sync.droneTime(st.s, st.stop, st.dwellT));
      const err = target - video.currentTime;
      // Walking stride by stride, the film keeps playing (slowly) between strides: it holds only once
      // the tourer has made no forward progress for HOLD_AFTER_MS (or goes back).
      if (st.moving && st.forward) lastForward = now;
      const goingBack = st.moving && !st.forward;
      // Paused (st.held: the ride stands, not at a stop's dwell): the film holds on this frame at once
      // (the owner 2026-11-24), not after HOLD_AFTER_MS.
      if (st.held) lastForward = -Infinity;
      const playing = !st.held && (st.stop != null || (!goingBack && now - lastForward < HOLD_AFTER_MS));
      // Moving off (resumed): the place's own film rate (st.rateHint, film seconds a second) at once,
      // rather than the rate learnt from the target's motion catching up over a few frames.
      if (playing && Number.isFinite(st.rateHint) && st.rateHint > 0.05 && (video.paused || rateEma < 0.05)) rateEma = st.rateHint;
      if (playing && lastTarget != null && dt > 0) {
        // A jump in the target (a stop's dwell beginning or ending, a minimap jump) is not speed:
        // it is left to the error and the seek rule, not fed into the rate.
        const d = target - lastTarget;
        if (Math.abs(d) <= Math.max(0.5, 16 * dt)) rateEma += (d / dt - rateEma) * Math.min(1, dt * 4);
      }
      lastTarget = target;
      // Watchdog: no frame to show for STALL_RESEEK_MS (a seek waiting on a segment that will not come):
      // seek again to the target as it is now, landing in what is buffered.
      if (video.readyState < 2) {
        if (stallSince == null) stallSince = now;
        else if (now - stallSince >= STALL_RESEEK_MS) {
          stallSince = now;
          stats.stallReseeks += 1;
          seek(target, now, 0, true);
        }
      } else stallSince = null;
      if (playing && rateEma > 0.05) {
        // A real jump: seek (inside the buffer that is local, no request, so up to once a second;
        // outside it, the seek budget).
        if (Math.abs(err) > SEEK_JUMP_S || force) seek(target, now, inBuffered(video.buffered, target) ? 1000 : SEEK_GAP_MS);
        // The slow correction only learns from small errors (a catch-up after a jump would wind it
        // up and leave the film ahead afterwards).
        if (Math.abs(err) < 1) bias = Math.max(-BIAS_MAX, Math.min(BIAS_MAX, bias + (err * dt) / (BIAS_S * RATE_CLOSE_S)));
        video.playbackRate = followRate(rateEma, err, bias);
        if (video.paused) video.play().catch(() => {});
      } else {
        // Standing or going backwards: hold; seek only for a visible error.
        if (!video.paused) video.pause();
        if (st.held) rateEma = 0;
        bias = 0;
        if (Math.abs(err) > HOLD_SEEK_S || force) seek(target, now, inBuffered(video.buffered, target) ? 1000 : SEEK_GAP_MS);
      }
      stats.rate = video.paused ? 0 : video.playbackRate;
      stats.err = err;
    },
    stats,
    /**
     * Show another film (a speed switch): its <video>, already at the place, and its clock against the
     * base film's ({toFilm, toBase}); the rate following starts afresh on it.
     */
    setFilm(v, m, key, rate = null) {
      video = v;
      if (Number.isFinite(rate) && Math.abs(rate) > 0.05) rateEma = Math.abs(rate);
      map = m || { toFilm: (t) => t, toBase: (t) => t };
      filmKey = key || 'base';
      frameT = 0;
      lastTarget = null;
      stallSince = null;
      bias = 0;
      force = false;
      lastSeek = 0;
      watchFrames(v);
    },
    get film() { return filmKey; },
    /**
     * The ground compass's state for the frame last drawn: {x, y (its centre, panel px), clamped, behind,
     * yaw, span, seams, bandAlpha, axes, text, box (what it covers)}; null with the old figure or before a frame.
     */
    instruments() {
      return instr;
    },
    /** The package's terrain grid (view/ground.js createTerrainGrid); kept, though nothing drawn lies on it now. */
    setTerrain(grid) {
      terrain = grid || null;
    },
    /** MSFS's ground along the route (simDzAt's document); a document that does not check out is refused. */
    setGround(doc) {
      simGround = simGroundOk(doc) ? doc : null;
      return !!simGround;
    },
    /** The ground the film's points sit on at route s: the route ground plus MSFS's dz (0 without a file). */
    groundAt(s) {
      return groundAt(s);
    },
    get video() { return video; },
    /** A jump (the minimap): the film may seek at once, whatever the gap since the last seek. */
    resync() {
      force = true;
    },
    /** Keep the tourer centred: a digital zoom (2x) panned to hold it near the centre. */
    setCentred(on) {
      centred = on;
      if (!on) video.style.transform = '';
    },
    /**
     * Where a place's ground point (at the route's ground height near s) falls in the panel, through
     * the last drawn frame's pose and crop: {x, y} in panel pixels (maybe outside it), or {behind: true}
     * when it is behind the camera; null before the first frame is drawn.
     */
    placePoint(lat, lon, s) {
      if (!lastPose) return null;
      const { pose, aspect, x0, y0, z, w, h } = lastPose;
      const p = projectPoint(pose, lat, lon, groundAt(s), hfov, aspect);
      if (!p) return { behind: true };
      return { x: (p.x - x0) * z * w, y: (p.y - y0) * z * h, behind: false };
    },
    /**
     * The place and the tourer as the panel will show them once the film has come to rest at film
     * time t (a stop's last dwell frame): the place's point {x, y} (or behind), and the figure's
     * circle to keep clear of. The crop is the one the centred zoom settles on (centred on the
     * figure, clamped to the frame). Panel pixels; null before the panel has a size.
     */
    restPoint(t, place, s, fig) {
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (!w || !h) return null;
      const pose = sync.poseAt(t);
      const aspect = w / h;
      const g = groundAt(s);
      const f = fig ? projectPoint(pose, fig.lat, fig.lon, fig.h ?? groundAt(fig.s) + (fig.up || 0), hfov, aspect) : null;
      let z = 1;
      let x0 = 0;
      let y0 = 0;
      if (centred) {
        z = ZOOM;
        const half = 0.5 / z;
        const fx = f && f.x > 0.01 && f.x < 0.99 && f.y > 0.01 && f.y < 0.99 ? f.x : cx;
        const fy = f && f.x > 0.01 && f.x < 0.99 && f.y > 0.01 && f.y < 0.99 ? f.y : cy;
        x0 = Math.max(half, Math.min(1 - half, fx)) - half;
        y0 = Math.max(half, Math.min(1 - half, fy)) - half;
      }
      const toPx = (p) => ({ x: (p.x - x0) * z * w, y: (p.y - y0) * z * h });
      const p = projectPoint(pose, place.lat, place.lon, g, hfov, aspect);
      let avoid = null;
      if (f) {
        const c = toPx(f);
        // Pixels per metre there: a point a metre across the view (as draw() measures it).
        const hd = (pose.heading * Math.PI) / 180;
        const q = offsetLatLon(fig.lat, fig.lon, fig.h ?? groundAt(fig.s) + (fig.up || 0), Math.cos(hd), -Math.sin(hd), 0);
        const r1 = projectPoint(pose, q.lat, q.lon, q.h, hfov, aspect);
        const ppm = r1 ? Math.hypot(toPx(r1).x - c.x, toPx(r1).y - c.y) : 1;
        // The ground compass (fig.compass): its constant size and the bearing's text beside it.
        const rr = fig.compass ? (window.innerWidth < NARROW_PX ? GROUND_R_NARROW : GROUND_R) + 12 : Math.max(28, 7 * ppm);
        if (c.x > 0 && c.x < w && c.y > 0 && c.y < h) avoid = { x: c.x, y: c.y, r: rr };
      }
      return { anchor: p ? toPx(p) : null, behind: !p, avoid, w, h };
    },
    /** The tourer figure's place in the panel and a radius about it (to keep clear of), or null. */
    figurePx() {
      if (!lastFigure) return null;
      if (lastFigure.kind === 'compass') return { x: lastFigure.x, y: lastFigure.y, r: lastFigure.r + 12 };
      // Its ground point, and room for a tram (about 12 m long) or a person with its shadow.
      return { x: lastFigure.x, y: lastFigure.y, r: Math.max(28, 7 * lastFigure.ppm) };
    },
    /**
     * Draw what the street view is looking at (view/frustum.js), from the shown frame's own camera pose:
     * look {id, lat, lon, s (the panorama's route s, for its ground), yaw, pitch, hfov, vfov, trusted}, the
     * ground beam from the panorama's position (view/frustum.js; trusted false: its marker only), flashing
     * on each new panorama while moving (dir not 0); look null (nothing shown
     * in the street view), a plain marker at the player's place. figure true: the old tourer instead (a
     * little walking person in Walk, a little tram in Ride, facing the way it moves). An edge arrow when
     * the apex (or the tourer) is out of shot. opts: trail (the route behind the tourer, orange), swing
     * (the legs' swing, -1..1, figure.js legSwing), dir (+1 or -1 while moving, 0 standing).
     */
    draw(s, latlon, mode, { trail = false, swing = 0, dir = 0, look = null, figure = false, paint = null } = {}) {
      if (dir) facing = dir > 0 ? 1 : -1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const pose = sync.poseAt(map.toBase(frameT || video.currentTime));
      const aspect = w / h;
      const now = performance.now();
      const dtS = coneT == null ? 0 : (now - coneT) / 1000;
      const proj = (lat, lon, gr) => projectPoint(pose, lat, lon, gr + 0.3, hfov, aspect); // the trail, on the ground
      const g = groundAt(s);
      const mT = projectPoint(pose, latlon.lat, latlon.lon, g, hfov, aspect); // the tourer (the trail's end)
      const tourerIn = mT && mT.x > 0.01 && mT.x < 0.99 && mT.y > 0.01 && mT.y < 0.99;
      // The shutter point (the owner, 2026-11-23: the ground compass's centre, as the old tram's place): the
      // tourer's own place on the route's ground, moving with the ride every frame.
      const lk = !figure ? look : null;
      const apex = { lat: latlon.lat, lon: latlon.lon, h: g };
      const m = mT;
      const inShot = m && m.x > 0.01 && m.x < 0.99 && m.y > 0.01 && m.y < 0.99;
      // Digital crop: zoom ZOOM about a centre that follows the tourer, clamped to the frame.
      let z = 1;
      let x0 = 0;
      let y0 = 0;
      if (centred) {
        z = ZOOM;
        if (inShot) {
          cx += (m.x - cx) * 0.15;
          cy += (m.y - cy) * 0.15;
        }
        const half = 0.5 / z;
        cx = Math.max(half, Math.min(1 - half, cx));
        cy = Math.max(half, Math.min(1 - half, cy));
        x0 = cx - half;
        y0 = cy - half;
        video.style.transformOrigin = '0 0';
        video.style.transform = `scale(${z}) translate(${(-x0 * 100).toFixed(3)}%, ${(-y0 * 100).toFixed(3)}%)`;
      }
      const toPx = (p) => [(p.x - x0) * z * w, (p.y - y0) * z * h];
      lastPose = { pose, aspect, x0, y0, z, w, h };
      // Trail (a setting, off by default): the route behind the tourer, in the accent colour.
      ctx.beginPath();
      let open = false;
      for (const r of trail ? route : []) {
        const ds = r[0] - s;
        if (ds > 0 || ds < -TRAIL_BACK_M) continue;
        const p = proj(r[1], r[2], r[3] + dzAt(r[0]));
        if (!p) {
          open = false;
          continue;
        }
        const [x, y] = toPx(p);
        if (open) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
        open = true;
      }
      if (tourerIn && open) {
        const [x, y] = toPx(mT);
        ctx.lineTo(x, y);
      }
      if (open) {
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.lineWidth = 6;
        ctx.strokeStyle = 'rgba(0,0,0,0.35)';
        ctx.stroke();
        ctx.lineWidth = 3.5;
        ctx.strokeStyle = 'rgba(235,110,25,0.95)';
        ctx.stroke();
      }
      const [px, py] = m ? toPx(m) : [w / 2, h * 2];
      const visible = inShot && px > 4 && px < w - 4 && py > 4 && py < h - 4;
      // The look (the ground compass's band): the street view's while a trusted panorama shows it; the
      // band eases out (and stays where it last was) while none is shown, a north unknown or the inset
      // faded. A riding inset's yaw is smoothed (switching panoramas with a little different heading); a
      // drag or a standing look's easing is followed at once.
      const trusted = !!lk && lk.trusted !== false;
      if (trusted) {
        bandYaw = smoothYaw(bandYaw, lk.yaw, dtS, { snap: !!lk.snap });
        bandHf = lk.hfov;
        bandSweep = !!lk.sweep;
      } else if (bandYaw == null) bandYaw = bearingOf(routeHeading(route, s, facing));
      bandA = bandAlphaStep(bandA, trusted ? 1 : 0, dtS);
      coneT = now;
      if (figure && visible) {
        // The old tourer figure, built in metres about its ground point and projected through this pose.
        const project = (e, n, u) => {
          const q = offsetLatLon(apex.lat, apex.lon, apex.h, e, n, u);
          const p = projectPoint(pose, q.lat, q.lon, q.h, hfov, aspect);
          return p ? toPx(p) : null;
        };
        const hd = (pose.heading * Math.PI) / 180;
        const r1 = project(Math.cos(hd), -Math.sin(hd), 0);
        const ppm = r1 ? Math.hypot(r1[0] - px, r1[1] - py) : 1;
        const fwd = routeHeading(route, s, facing);
        drawFigure(ctx, project, cameraOffset(pose, latlon.lat, latlon.lon, g), ppm, mode, fwd, mode === 'ride' ? 0 : swing);
        lastFigure = { x: px, y: py, ppm, fwd, kind: 'figure' };
        instr = null;
      } else if (!figure) {
        // The ground compass (view/instruments.js): a circle on the ground about the shutter point, a
        // constant size on screen, its shape from this pose (eased over a few frames), clamped to the
        // frame's edge when the point is off it or behind the camera.
        const r = typeof window !== 'undefined' && window.innerWidth < NARROW_PX ? GROUND_R_NARROW : GROUND_R;
        const at = (e, n) => {
          const q = offsetLatLon(apex.lat, apex.lon, apex.h + 0.2, e, n, 0);
          const p = projectPoint(pose, q.lat, q.lon, q.h, hfov, aspect);
          return p ? toPx(p) : null;
        };
        const c0 = at(0, 0);
        const STEP_M = 5;
        gAxes = smoothAxes(gAxes, groundAxes(c0, at(STEP_M, 0), at(0, STEP_M), STEP_M, r), dtS) || { E: [r, 0], N: [0, -r * 0.5] };
        let side = 0;
        if (!c0) {
          // Behind the camera: toward the side it is on.
          const k = Math.cos((pose.lat * Math.PI) / 180);
          side = Math.sin(Math.atan2((apex.lon - pose.lon) * k, apex.lat - pose.lat) - (pose.heading * Math.PI) / 180);
        }
        const ctr = clampCentre(c0 ? { x: c0[0], y: c0[1] } : null, w, h, ellipseHalf(gAxes), { side });
        // A new photo in the inset while moving: the band flashes (at most every FLASH_GAP_MS).
        if (lk && lk.id != null && lk.id !== lastShutter) {
          if (lastShutter != null && dir !== 0 && (flashT0 == null || now - flashT0 >= FLASH_GAP_MS)) {
            flashT0 = now;
            stats.flashes += 1;
          }
          lastShutter = lk.id;
        }
        const flash = flashAlpha(now, flashT0);
        const band = bandOf({ yaw: bandYaw, hfov: bandHf, sweep: bandSweep });
        const text = trusted ? headingText(bandYaw) : null;
        const box = drawGroundCompass(ctx, ctr.x, ctr.y, gAxes, { band: { ...band, alpha: bandA, flash }, text, w });
        const rd = (v) => v.map((x) => +x.toFixed(1));
        const { hx, hy } = ellipseHalf(gAxes);
        lastFigure = { x: ctr.x, y: ctr.y, r: Math.max(hx, hy), kind: 'compass', clamped: ctr.clamped, behind: !c0, trusted,
          yaw: bandYaw, target: trusted ? lk.yaw : null, hfov: bandHf, sweep: bandSweep, span: band.span, seams: band.seams,
          bandAlpha: +bandA.toFixed(2), flash: +flash.toFixed(2), axes: { E: rd(gAxes.E), N: rd(gAxes.N) }, hx: +hx.toFixed(1), hy: +hy.toFixed(1),
          text, box: { x: Math.round(box.x), y: Math.round(box.y), w: Math.round(box.w), h: Math.round(box.h) } };
        instr = lastFigure;
      } else {
        lastFigure = null;
        instr = null;
        // The figure out of shot: an arrow at the frame's edge pointing to the tourer.
        let dx = 0;
        let dy = 1;
        if (m) {
          dx = px - w / 2;
          dy = py - h / 2;
        }
        const len = Math.hypot(dx, dy) || 1;
        const ux = dx / len;
        const uy = dy / len;
        const k = Math.min((w / 2 - 22) / Math.max(Math.abs(ux), 1e-6), (h / 2 - 22) / Math.max(Math.abs(uy), 1e-6));
        const ex = w / 2 + ux * k;
        const ey = h / 2 + uy * k;
        ctx.save();
        ctx.translate(ex, ey);
        ctx.rotate(Math.atan2(uy, ux));
        ctx.beginPath();
        ctx.moveTo(14, 0);
        ctx.lineTo(-8, -10);
        ctx.lineTo(-8, 10);
        ctx.closePath();
        ctx.fillStyle = '#eb6e19';
        ctx.strokeStyle = '#fff';
        ctx.lineWidth = 2;
        ctx.fill();
        ctx.stroke();
        ctx.restore();
        label(ctx, centred ? 'Tourer out of frame' : 'You', Math.max(6, Math.min(w - 140, ex - ux * 34 - 20)),
          Math.max(16, Math.min(h - 8, ey - uy * 34 + 4)));
      }
      // Whatever else is drawn in this frame's terms (the ambient labels): project(lat, lon, ellipsoid
      // height) -> [x, y] panel pixels or null behind; tb the base-film time of the frame shown.
      if (paint) {
        const project = (lat, lon, hh) => {
          const p = projectPoint(pose, lat, lon, hh, hfov, aspect);
          return p ? toPx(p) : null;
        };
        paint(ctx, project, w, h, map.toBase(frameT || video.currentTime));
      }
    },
  };
}

const ZOOM = 2;
let lastFigure = null; // where the figure was last drawn (checks: window.__vtour.figure)
export const figureShown = () => lastFigure;

function label(ctx, text, x, y) {
  ctx.font = 'bold 13px Arial';
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(0,0,0,0.75)';
  ctx.fillStyle = '#fff';
  ctx.strokeText(text, x, y);
  ctx.fillText(text, x, y);
}
