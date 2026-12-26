// Pointer gestures on the street view, one code path for touch, pen and mouse (pointer events). Pure:
// the app feeds pointer downs, moves and ups with their times, calls tick() every frame, and acts on
// the events that come back:
//   tap {x, y}          a press that moved less than slopPx and lifted before holdMs
//   doubletap {x, y}    a tap pressed within doubleMs of the last one's lift, within doubleSlopPx (only when the first tap's down asked
//                       for it with waitDouble: otherwise each tap is reported at once, unhurried)
//   holdstart / holdend a press kept still for holdMs, until it lifts (or is cancelled); a lift whose
//                       own time is under holdMs after its press (a busy page ran the tick first) also
//                       reports tap {late: true}
//   dragstart {x, y} / drag {dx, dy} / dragend
//                       one pointer moved more than slopPx: its moves from there on
//   pinchstart / pinch {scale} / pinchend
//                       two pointers: scale is the change of their distance since the last pinch event
//   runstart / runend   a second pointer down during a hold, until it (or the hold) lifts
// A tap waiting to see whether a second comes is reported as a tap when a hold or drag starts, or when
// doubleMs passes.

export const GESTURE = { slopPx: 10, holdMs: 300, doubleMs: 320, doubleSlopPx: 40 };

export function createGestures(cfg = GESTURE) {
  const pts = new Map(); // id -> {x0, y0, x, y, t0}
  let mode = null; // null | 'pending' | 'drag' | 'hold' | 'pinch' | 'rest' (a pinch's last finger)
  let waitDouble = false;
  let pendingTap = null; // {x, y, t}
  let pinchD = 0;
  let primary = null; // the pointer a tap, hold or drag belongs to
  let runner = null; // a second pointer down during a hold (run)

  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const pair = () => [...pts.values()].slice(0, 2);
  function flushTap(out) {
    if (pendingTap) {
      out.push({ type: 'tap', x: pendingTap.x, y: pendingTap.y });
      pendingTap = null;
    }
  }

  return {
    get mode() { return mode; },
    get pending() { return !!pendingTap; },
    /** opts.waitDouble: hold this tap back for doubleMs in case a second makes a double tap. */
    down(id, x, y, t, opts = {}) {
      const out = [];
      if (pendingTap && t - pendingTap.t > cfg.doubleMs) flushTap(out);
      pts.set(id, { x0: x, y0: y, x, y, t0: t });
      if (pts.size === 1) {
        mode = 'pending';
        primary = id;
        waitDouble = !!opts.waitDouble;
      } else if (mode === 'hold' && runner == null) {
        runner = id;
        out.push({ type: 'runstart' });
      } else if (pts.size === 2 && (mode === 'pending' || mode === 'drag')) {
        if (mode === 'drag') out.push({ type: 'dragend' });
        flushTap(out);
        mode = 'pinch';
        const [a, b] = pair();
        pinchD = Math.max(1, dist(a, b));
        out.push({ type: 'pinchstart' });
      }
      return out;
    },
    move(id, x, y) {
      const out = [];
      const p = pts.get(id);
      if (!p || (mode !== 'pinch' && id !== primary)) {
        if (p) {
          p.x = x;
          p.y = y;
        }
        return out;
      }
      const px = p.x;
      const py = p.y;
      p.x = x;
      p.y = y;
      if (mode === 'pending' && Math.hypot(x - p.x0, y - p.y0) > cfg.slopPx) {
        flushTap(out);
        mode = 'drag';
        out.push({ type: 'dragstart', x: p.x0, y: p.y0 });
        out.push({ type: 'drag', dx: x - p.x0, dy: y - p.y0 });
      } else if (mode === 'drag') {
        out.push({ type: 'drag', dx: x - px, dy: y - py });
      } else if (mode === 'pinch' && pts.size >= 2) {
        const [a, b] = pair();
        const d = Math.max(1, dist(a, b));
        out.push({ type: 'pinch', scale: d / pinchD });
        pinchD = d;
      }
      return out;
    },
    up(id, x, y, t) {
      const out = [];
      const p = pts.get(id);
      if (!p) return out;
      if (x != null) {
        p.x = x;
        p.y = y;
      }
      pts.delete(id);
      if (mode === 'pinch') {
        out.push({ type: 'pinchend' });
        mode = pts.size ? 'rest' : null;
        return out;
      }
      if (runner != null && (id === runner || id === primary)) {
        out.push({ type: 'runend' });
        const was = runner;
        runner = null;
        if (id === was) return out; // the hold goes on
      }
      if (id !== primary) {
        if (!pts.size) mode = null;
        return out;
      }
      primary = null;
      if (mode === 'pending') {
        if (pendingTap && p.t0 - pendingTap.t <= cfg.doubleMs && Math.hypot(p.x - pendingTap.x, p.y - pendingTap.y) <= cfg.doubleSlopPx) {
          pendingTap = null;
          out.push({ type: 'doubletap', x: p.x, y: p.y });
        } else {
          flushTap(out);
          if (waitDouble) pendingTap = { x: p.x, y: p.y, t };
          else out.push({ type: 'tap', x: p.x, y: p.y });
        }
      } else if (mode === 'hold') {
        out.push({ type: 'holdend' });
        if (t - p.t0 < cfg.holdMs) out.push({ type: 'tap', x: p.x, y: p.y, late: true });
      } else if (mode === 'drag') out.push({ type: 'dragend' });
      mode = pts.size ? 'rest' : null;
      return out;
    },
    /** A pointer the browser took away (pointercancel): end whatever it was doing, no tap. */
    cancel(id) {
      const out = [];
      if (!pts.has(id)) return out;
      pts.delete(id);
      if (runner != null && (id === runner || id === primary)) {
        out.push({ type: 'runend' });
        const was = runner;
        runner = null;
        if (id === was) return out;
      }
      if (mode === 'pinch') out.push({ type: 'pinchend' });
      else if (id === primary && mode === 'hold') out.push({ type: 'holdend' });
      else if (id === primary && mode === 'drag') out.push({ type: 'dragend' });
      else if (id !== primary && mode !== 'rest') {
        if (!pts.size) mode = null;
        return out;
      }
      if (id === primary) primary = null;
      mode = pts.size ? 'rest' : null;
      return out;
    },
    /** Call every frame: starts a hold, and reports a held-back tap once no second tap came. */
    tick(t) {
      const out = [];
      if (pendingTap && t - pendingTap.t > cfg.doubleMs && mode !== 'pending') flushTap(out);
      if (mode === 'pending' && pts.size === 1) {
        const p = [...pts.values()][0];
        if (t - p.t0 >= cfg.holdMs) {
          flushTap(out);
          mode = 'hold';
          out.push({ type: 'holdstart', x: p.x0, y: p.y0 });
        }
      }
      return out;
    },
  };
}
