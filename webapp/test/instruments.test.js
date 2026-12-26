import assert from 'node:assert/strict';
import test from 'node:test';

import {
  headingText, pitchAlpha, vcovOf, pitchY, pitchText, placePitch, drawPitchScale, groundAxes, smoothAxes, rimPoint, ellipseHalf,
  clampCentre, bandOf, bandAlphaStep, drawGroundCompass, GROUND_R, GROUND_MIN_RATIO, ELLIPSE_TAU_S, BAND_TAU_S,
  PITCH_HOLD_MS, PITCH_FADE_MS, PITCH_W, PITCH_H,
} from '../src/view/instruments.js';

test('the heading in words: whole degrees and the nearest of eight points', () => {
  assert.equal(headingText(275), '275° W');
  assert.equal(headingText(359.6), '0° N');
  assert.equal(headingText(-90), '270° W');
  assert.equal(headingText(44), '44° NE');
  assert.equal(headingText(155), '155° SE');
  assert.equal(headingText(158), '158° S', 'nearer S (180) than SE (135)');
  assert.equal(headingText(200), '200° S');
});

test('the ground ellipse from a known projection: its major semi-axis GROUND_R, north and east where they fall', () => {
  const c = [500, 300];
  // Straight down, north up the screen, 4 px a metre: a circle.
  const top = groundAxes(c, [520, 300], [500, 280], 5, GROUND_R);
  assert.deepEqual(top, { E: [GROUND_R, 0], N: [0, -GROUND_R] });
  // Oblique (north foreshortened to half): east across at full size, north up at half.
  const ob = groundAxes(c, [520, 300], [500, 290], 5, GROUND_R);
  assert.deepEqual(ob, { E: [GROUND_R, 0], N: [0, -GROUND_R / 2] });
  // Further off (1 px a metre): the same size on screen.
  assert.deepEqual(groundAxes(c, [505, 300], [500, 297.5], 5, GROUND_R), ob);
  // Turned 90 degrees (the camera looking east): north to the left, east up.
  const tu = groundAxes(c, [500, 290], [480, 300], 5, GROUND_R);
  assert.ok(Math.abs(tu.N[0] + GROUND_R) < 1e-9 && Math.abs(tu.E[1] + GROUND_R / 2) < 1e-9, JSON.stringify(tu));
  // A grazing view: never flatter than GROUND_MIN_RATIO.
  const gr = groundAxes(c, [520, 300], [500, 299], 5, GROUND_R);
  const { hx, hy } = ellipseHalf(gr);
  assert.ok(Math.abs(hx - GROUND_R) < 1e-9 && Math.abs(hy - GROUND_R * GROUND_MIN_RATIO) < 1e-9, `${hx} ${hy}`);
  // The rim: bearing 90 (east) at E, 0 (north) at N.
  assert.deepEqual(rimPoint(500, 300, ob, 90).map((x) => +x.toFixed(9)), [500 + GROUND_R, 300]);
  assert.deepEqual(rimPoint(500, 300, ob, 0).map((x) => +x.toFixed(9)), [500, 300 - GROUND_R / 2]);
  assert.equal(groundAxes(c, null, [500, 290], 5, GROUND_R), null, 'behind the camera');
  assert.equal(groundAxes(c, [520, 300], [540, 300], 5, GROUND_R), null, 'degenerate');
});

test('the ellipse eases over a few frames (no jitter as the projection updates)', () => {
  const a = { E: [35, 0], N: [0, -10] };
  const b = { E: [35, 0], N: [0, -20] };
  const one = smoothAxes(a, b, 1 / 60);
  assert.ok(Math.abs(one.N[1] - (-10 - 10 * (1 - Math.exp(-1 / 60 / ELLIPSE_TAU_S)))) < 1e-9);
  assert.ok(one.N[1] > -12, 'a frame: a small part of the way');
  assert.ok(Math.abs(smoothAxes(a, b, 1).N[1] + 20) < 0.01, 'there within a second');
  assert.equal(smoothAxes(null, b, 1 / 60), b);
  assert.equal(smoothAxes(a, null, 1 / 60), a, 'not worked out this frame: kept');
});

test('the band: about 210 degrees for three 70 degree screens with ticks where they meet; one inset its hfov', () => {
  assert.deepEqual(bandOf({ yaw: 227, hfov: 70, sweep: true }), { from: 122, to: 332, span: 210, seams: [192, 262] });
  assert.deepEqual(bandOf({ yaw: 10, hfov: 60 }), { from: -20, to: 40, span: 60, seams: [] });
  assert.equal(bandOf({ yaw: 0, hfov: 150, sweep: true }).span, 360, 'never more than the whole rim');
  // Fading with no street view, and back.
  assert.equal(bandAlphaStep(null, 1, 0), 1);
  assert.ok(Math.abs(bandAlphaStep(1, 0, BAND_TAU_S) - Math.exp(-1)) < 1e-9);
  assert.ok(bandAlphaStep(1, 0, 2) < 0.001);
  assert.ok(bandAlphaStep(0, 1, 2) > 0.999);
});

test('clamped to the nearest frame edge, inset by its size, when off the frame or behind the camera', () => {
  const half = { hx: 35, hy: 20 };
  assert.deepEqual(clampCentre({ x: 400, y: 300 }, 960, 540, half), { x: 400, y: 300, clamped: false });
  assert.deepEqual(clampCentre({ x: 1400, y: 300 }, 960, 540, half), { x: 960 - 35 - 12, y: 300, clamped: true });
  assert.deepEqual(clampCentre({ x: -50, y: -80 }, 960, 540, half), { x: 35 + 12, y: 20 + 12, clamped: true });
  assert.deepEqual(clampCentre(null, 960, 540, half, { side: 0.8 }), { x: 960 - 35 - 12, y: 540 - 20 - 12, clamped: true });
  assert.deepEqual(clampCentre(null, 960, 540, half), { x: 480, y: 540 - 20 - 12, clamped: true });
});

test('the pitch scale: shown for PITCH_HOLD_MS after a look gesture, then fading; coverage and words', () => {
  assert.equal(pitchAlpha(1000, null), 0);
  assert.equal(pitchAlpha(1000 + PITCH_HOLD_MS, 1000), 1);
  assert.equal(pitchAlpha(1000 + PITCH_HOLD_MS + PITCH_FADE_MS / 2, 1000), 0.5);
  assert.equal(pitchAlpha(1000 + PITCH_HOLD_MS + PITCH_FADE_MS, 1000), 0);
  assert.equal(vcovOf({ vfovDeg: 120 }), 60, 'a partial panorama: 60° above and below the horizon');
  assert.equal(vcovOf({ vfovDeg: 180 }), 90);
  assert.equal(vcovOf({}), 90);
  assert.equal(pitchY(90, 10, 80), 10);
  assert.equal(pitchY(0, 10, 80), 50);
  assert.equal(pitchY(-90, 10, 80), 90);
  assert.equal(pitchY(-120, 10, 80), 90, 'clamped');
  assert.equal(pitchText(31.6), '+32°');
  assert.equal(pitchText(-15.2), '−15°');
  assert.equal(pitchText(0.3), '0°');
});

test('the pitch scale sits just above the centre street screen in the triptych, beside a single inset', () => {
  const centre = { left: 470, top: 430, width: 315, height: 186 };
  const a = placePitch(centre, { vw: 1280, minTop: 10 });
  assert.deepEqual(a, { x: Math.round(470 + 315 / 2 - PITCH_W / 2), y: 430 - 6 - PITCH_H, w: PITCH_W, h: PITCH_H, side: 'above' });
  const inset = { left: 15, top: 715, width: 198, height: 114 };
  const b = placePitch(inset, { vw: 390, above: false });
  assert.equal(b.side, 'right');
  assert.equal(b.x, 15 + 198 + 6);
  assert.ok(b.y + b.h > inset.top && b.y < inset.top + inset.height, 'beside it, level with it');
  // The stop's name over the strip, where the scale would go: above it instead.
  const name = { x: 430, y: 385, w: 395, h: 30 };
  const c = placePitch(centre, { vw: 1280, minTop: 10, avoid: [name] });
  assert.equal(c.side, 'above');
  assert.equal(c.y, 385 - 6 - PITCH_H);
  const full = { left: 0, top: 0, width: 390, height: 300 };
  assert.equal(placePitch(full, { vw: 390, above: false }).side, 'inside');
});

// A canvas context that records what is drawn.
function recorder() {
  const calls = [];
  const ctx = new Proxy({}, {
    get(t, k) {
      if (k in t) return t[k];
      return (...args) => calls.push([k, ...args]);
    },
    set(t, k, v) {
      t[k] = v;
      calls.push([`=${String(k)}`, v]);
      return true;
    },
  });
  return { ctx, calls };
}

test('drawing: a rim with no fill, the band in orange (faded with no street view), the bearing beside it', () => {
  const ax = { E: [35, 0], N: [0, -15] };
  const { ctx, calls } = recorder();
  const box = drawGroundCompass(ctx, 300, 200, ax, { band: { ...bandOf({ yaw: 0, hfov: 70, sweep: true }), alpha: 1 }, text: '0° N', w: 960 });
  assert.ok(!calls.some((c) => c[0] === 'fill' && false));
  const fills = calls.filter((c) => c[0] === '=fillStyle').map((c) => c[1]);
  assert.ok(!fills.some((f) => /^rgba\(0,0,0/.test(f)), 'no dark fill');
  assert.ok(calls.some((c) => c[0] === '=strokeStyle' && c[1] === 'rgba(235,110,25,0.950)'), 'the band');
  const texts = calls.filter((c) => c[0] === 'fillText').map((c) => c[1]);
  assert.deepEqual(texts, ['N', '0° N']);
  const at = calls.find((c) => c[0] === 'fillText' && c[1] === '0° N');
  assert.ok(at[2] > 300 + 35, 'right of the ellipse');
  assert.ok(box.x <= 300 - 35 && box.x + box.w >= at[2]);
  const { ctx: c2, calls: k2 } = recorder();
  drawGroundCompass(c2, 940, 200, ax, { band: { ...bandOf({ yaw: 0, hfov: 70 }), alpha: 0 }, text: '0° N', w: 960 });
  assert.ok(!k2.some((c) => c[0] === '=strokeStyle' && /^rgba\(235,110,25/.test(c[1])), 'faded: no band');
  assert.ok(k2.find((c) => c[0] === 'fillText' && c[1] === '0° N')[2] < 940 - 35, 'at the right edge: the bearing on the left');
  const { ctx: c3, calls: k3 } = recorder();
  drawPitchScale(c3, PITCH_W, PITCH_H, { pitch: 30, cov: 60 });
  assert.ok(k3.some((c) => c[0] === 'fillText' && c[1] === '+30°'));
  assert.ok(k3.some((c) => c[0] === '=strokeStyle' && c[1] === 'rgba(140,140,140,0.6)'), 'the range not covered greyed');
});
