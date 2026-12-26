// What the on-screen controls and the street view's gestures do, in terms of the keyboard's own
// presses (tour/controller.js press/release), so touch and keys share one behaviour. Pure.

import { press, release, canLook, glideToPano, dragLook, zoomLook, rideEntry, spurPaced, DEFAULT_FOV } from '../tour/controller.js';
import { speedText } from '../tour/speeds.js';

export const LAYOUTS = ['sbs', 'pip', 'off'];
export const LAYOUT_LABEL = { sbs: 'Side by side', pip: 'Picture in picture', off: 'Drone off' };

/** The next drone layout: side by side -> picture in picture -> off -> side by side. */
export const nextLayout = (cur) => LAYOUTS[(LAYOUTS.indexOf(cur) + 1) % LAYOUTS.length];

/** Whether a double tap would do anything (face ahead): only then does a tap wait for a second. */
export function lookedAway(t) {
  return Math.abs(t.look.yaw) > 1 || Math.abs(t.look.pitch) > 1 || Math.abs(t.look.fov - DEFAULT_FOV) > 1;
}

/**
 * A street-view gesture (input/gestures.js event) on the tour. Walk: tap one stride forward, hold to
 * walk on (released onto a whole stride), double tap face ahead, drag look (gliding onto the nearer
 * pano first between two), pinch zoom. Ride: tap (or a still press of any length) pause / resume,
 * drag and pinch while paused.
 * look: {w, h, fov} of the view for turning drag pixels into degrees.
 */
export function streetGesture(t, ev, look) {
  switch (ev.type) {
    case 'tap':
      // A late tap (a hold the page started before the lift arrived): its hold already did the work.
      if (ev.late) return true;
      if (t.mode === 'walk') {
        // A tap while a stride is still under way is kept for when it ends (one at most), so a
        // rhythm of taps is never lost; pumpTaps() takes it.
        if (walking(t)) t.queuedTap = true;
        else {
          press(t, 'ArrowUp');
          release(t, 'ArrowUp');
        }
      } else press(t, ' ');
      return true;
    case 'doubletap':
      press(t, 'r');
      return true;
    case 'holdstart':
      if (t.mode === 'walk') press(t, 'ArrowUp');
      return true;
    case 'runstart':
      press(t, 'Shift');
      return true;
    case 'runend':
      release(t, 'Shift');
      return true;
    case 'holdend':
      // Ride has no hold: a long still press is a tap there (pause / resume).
      if (t.mode === 'walk') release(t, 'ArrowUp');
      else press(t, ' ');
      return true;
    case 'dragstart':
      if (!canLook(t)) glideToPano(t);
      return true;
    case 'drag': {
      if (!canLook(t) || !look) return false;
      const hf = t.look.fov;
      const vf = (2 * Math.atan(Math.tan((hf * Math.PI) / 360) * (look.h / look.w)) * 180) / Math.PI;
      dragLook(t, (-ev.dx * hf) / look.w, (ev.dy * vf) / look.h);
      return true;
    }
    case 'pinchstart':
      if (!canLook(t)) glideToPano(t);
      return true;
    case 'pinch':
      if (!canLook(t)) return false;
      zoomLook(t, 1 / ev.scale); // fingers apart: zoom in (a narrower view)
      return true;
    default:
      return false;
  }
}

const walking = (t) => !!(t.step || t.stride || t.pending);

/** Every frame: a tap kept back during a stride takes its stride once that one has ended. */
export function pumpTaps(t) {
  if (!t.queuedTap) return false;
  if (t.mode !== 'walk') {
    t.queuedTap = false;
    return false;
  }
  if (walking(t)) return false;
  t.queuedTap = false;
  press(t, 'ArrowUp');
  release(t, 'ArrowUp');
  return true;
}

/** The back button: down and up are the ↓ key's press and release (tap a stride, hold to walk back). */
export function backButton(t, down) {
  if (down) press(t, 'ArrowDown');
  else release(t, 'ArrowDown');
}

/** The Ride bar: 'slower' (−), 'pause' (pause / resume) and 'faster' (+). */
export function rideAction(t, action) {
  if (action === 'slower') press(t, '-');
  else if (action === 'faster') press(t, '+');
  else if (action === 'pause') press(t, ' ');
}

/** The Ride bar's readout and the pause button's state. */
export function rideStatus(t) {
  const paused = !!(t.paused || t.dwell);
  return { paused, label: t.dwell ? 'at a stop' : t.paused ? 'paused' : spurPaced(t) ? 'walking pace' : speedText(rideEntry(t)) };
}

/** The Walk / Ride switch. */
export function toggleMode(t) {
  press(t, 'm');
}
