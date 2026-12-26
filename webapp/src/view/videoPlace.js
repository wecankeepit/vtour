// Where a stop's video window goes (pure): a 16:9 picture over a control bar, anchored to the place
// it shows (a point in panel pixels: the drone panel projects the place's ground point through the
// current pose; the street view through the bearing from the pano). It prefers to sit above the point
// with a short leader to it, then below, right, left; it never covers the tourer figure when another
// side will do, never covers the point itself, and is always fully inside the panel. A point off the
// frame (or behind the camera) pins the window to the nearest edge with a direction hint instead of
// a leader.

export const BAR_H = 52; // the control bar under the picture (44 px buttons)
export const MARGIN = 8;
export const GAP = 18; // window edge to the anchor point (the leader's length)
export const W_FRAC = 0.42; // 42% of the panel's width ...
export const W_MIN = 280; // ... but at least this
export const W_MAX = 560; // ... and at most this
export const COMPACT = { w: 520, h: 320 }; // a smaller panel: the window may fill its width

const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
const R = 6371008.8;
const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;

/** The window's size in a panel: {w, h, compact} (h includes the bar, and extraH: the captions band). */
export function windowSize(panelW, panelH, extraH = 0) {
  const compact = panelW < COMPACT.w || panelH < COMPACT.h;
  let w = compact ? panelW - 2 * MARGIN : clamp(panelW * W_FRAC, W_MIN, W_MAX);
  w = Math.min(w, panelW - 2 * MARGIN, ((panelH - 2 * MARGIN - BAR_H - extraH) * 16) / 9);
  w = Math.max(80, Math.floor(w));
  return { w, h: Math.round((w * 9) / 16) + BAR_H + extraH, compact };
}

const overlapsCircle = (r, c) => {
  if (!c) return false;
  const nx = clamp(c.x, r.x, r.x + r.w);
  const ny = clamp(c.y, r.y, r.y + r.h);
  return Math.hypot(c.x - nx, c.y - ny) < c.r;
};
const contains = (r, p, pad = 2) => p.x > r.x - pad && p.x < r.x + r.w + pad && p.y > r.y - pad && p.y < r.y + r.h + pad;

/**
 * placeWindow({panelW, panelH, anchor: {x, y} | null, behind, avoid: {x, y, r} | null, path: [{x, y}] | null}) ->
 *   {x, y, w, h, compact, side: 'above'|'below'|'right'|'left'|'pinned', leader: {x1, y1, x2, y2} | null,
 *    hint: null | 'left'|'right'|'up'|'down'|'behind'}
 */
export function placeWindow({ panelW, panelH, anchor = null, behind = false, avoid = null, path = null, extraH = 0 }) {
  const { w, h, compact } = windowSize(panelW, panelH, extraH);
  const xMax = panelW - MARGIN - w;
  const yMax = panelH - MARGIN - h;
  const inFrame = anchor && !behind && anchor.x >= 0 && anchor.x <= panelW && anchor.y >= 0 && anchor.y <= panelH;
  if (!inFrame) {
    // Pinned to the edge nearest the place, with a hint of where it is (none when there is no place).
    let hint = behind ? 'behind' : null;
    let x = (panelW - w) / 2;
    let y = yMax;
    if (anchor && !behind) {
      const dx = (anchor.x - panelW / 2) / panelW;
      const dy = (anchor.y - panelH / 2) / panelH;
      if (Math.abs(dx) >= Math.abs(dy)) {
        hint = dx < 0 ? 'left' : 'right';
        x = dx < 0 ? MARGIN : xMax;
        y = clamp(anchor.y - h / 2, MARGIN, yMax);
      } else {
        hint = dy < 0 ? 'up' : 'down';
        y = dy < 0 ? MARGIN : yMax;
        x = clamp(anchor.x - w / 2, MARGIN, xMax);
      }
    }
    return { x: Math.round(x), y: Math.round(y), w, h, compact, side: 'pinned', leader: null, hint };
  }
  const a = anchor;
  // The sizes to try: the panel's own, then the floor size (a smaller window clear of the figure beats
  // a full one over it).
  const sizes = [{ w, h }];
  if (w > W_MIN) sizes.push({ w: W_MIN, h: Math.round((W_MIN * 9) / 16) + BAR_H + extraH });
  const bySize = sizes.map((s) => sideCandidates(a, s.w, s.h, panelW, panelH));
  const off = (c) => !contains(c, a); // never over the point itself
  // Clear of the figure: the window, and its leader to the place (a line drawn through the walker is
  // as bad as a window over it).
  const clearFig = (c) => off(c) && !overlapsCircle(c, avoid) && !leaderCrosses(edgeLeader(c, a), avoid);
  // path: where the point passes before it comes to rest (a drone orbiting a stop); clear of it too
  // is better, but clearing the figure at rest comes first.
  const clearPath = (c) => !(path || []).some((q) => contains(c, q, 0));
  // Within a test: the proper gap from the point first (side order, each side centred then slid along
  // it), then squeezed against the panel's edge.
  // Squeezed, the one that keeps farthest from the point (up to GAP), so the leader does not vanish.
  const room = (c) => Math.min(GAP, Math.hypot(a.x - clamp(a.x, c.x, c.x + c.w), a.y - clamp(a.y, c.y, c.y + c.h)));
  const find = (list, test) => list.find((c) => c.gapOk && test(c))
    || list.filter(test).reduce((best, c) => (!best || room(c) > room(best) + 0.5 ? c : best), null);
  const pick = find(bySize[0], (c) => clearFig(c) && clearPath(c)) || find(bySize[0], clearFig)
    || (bySize[1] && (find(bySize[1], (c) => clearFig(c) && clearPath(c)) || find(bySize[1], clearFig)))
    || find(bySize[0], (c) => off(c) && clearPath(c)) || find(bySize[0], off)
    || (bySize[1] && find(bySize[1], off)) || bySize[0][0];
  return { x: Math.round(pick.x), y: Math.round(pick.y), w: pick.w, h: pick.h, compact, side: pick.side, leader: edgeLeader(pick, a), hint: null };
}

const SLIDE_STEP = 12; // px between the positions tried along a side

/**
 * The places a w x h window can take on each side of point a (above, below, right, left), each side
 * centred on the point first, then slid along that side a step at a time each way to the panel's
 * edges; always inside the panel. gapOk: GAP from the point as wanted (not squeezed by the edge).
 */
function sideCandidates(a, w, h, panelW, panelH) {
  const xMax = Math.max(MARGIN, panelW - MARGIN - w);
  const yMax = Math.max(MARGIN, panelH - MARGIN - h);
  const sides = [
    { side: 'above', alongX: true, c: a.x - w / 2, perp: a.y - GAP - h },
    { side: 'below', alongX: true, c: a.x - w / 2, perp: a.y + GAP },
    { side: 'right', alongX: false, c: a.y - h / 2, perp: a.x + GAP },
    { side: 'left', alongX: false, c: a.y - h / 2, perp: a.x - GAP - w },
  ];
  const out = [];
  for (const s of sides) {
    const [pLo, pHi] = s.alongX ? [MARGIN, yMax] : [MARGIN, xMax];
    const [lo, hi] = s.alongX ? [MARGIN, xMax] : [MARGIN, yMax];
    const perp = clamp(s.perp, pLo, pHi);
    const gapOk = Math.abs(perp - s.perp) < 0.5;
    const c0 = clamp(s.c, lo, hi);
    const along = [c0];
    for (let k = 1; c0 - k * SLIDE_STEP > lo || c0 + k * SLIDE_STEP < hi; k += 1) {
      if (c0 - k * SLIDE_STEP > lo) along.push(c0 - k * SLIDE_STEP);
      if (c0 + k * SLIDE_STEP < hi) along.push(c0 + k * SLIDE_STEP);
    }
    if (!along.includes(lo)) along.push(lo);
    if (!along.includes(hi)) along.push(hi);
    for (const v of along) out.push({ side: s.side, gapOk, x: s.alongX ? v : perp, y: s.alongX ? perp : v, w, h });
  }
  return out;
}

/** Whether a leader line passes through circle c. */
function leaderCrosses(l, c) {
  if (!l || !c) return false;
  const dx = l.x2 - l.x1;
  const dy = l.y2 - l.y1;
  const len2 = dx * dx + dy * dy;
  const t = len2 ? clamp(((c.x - l.x1) * dx + (c.y - l.y1) * dy) / len2, 0, 1) : 0;
  return Math.hypot(c.x - (l.x1 + t * dx), c.y - (l.y1 + t * dy)) < c.r;
}

/** The leader from the window's edge nearest the point (10 px in from its corners where it can be). */
function edgeLeader(r, a) {
  if (contains(r, a, 0)) return null;
  let x1 = clamp(a.x, r.x, r.x + r.w);
  let y1 = clamp(a.y, r.y, r.y + r.h);
  if (y1 === r.y || y1 === r.y + r.h) x1 = clamp(x1, r.x + Math.min(10, r.w / 2), r.x + r.w - Math.min(10, r.w / 2));
  else y1 = clamp(y1, r.y + Math.min(10, r.h / 2), r.y + r.h - Math.min(10, r.h / 2));
  return { x1: Math.round(x1), y1: Math.round(y1), x2: Math.round(a.x), y2: Math.round(a.y) };
}

/**
 * A window placed once and kept: get(key, compute) computes the placement the first time and again
 * only when key changes (another stop, another panel, a resize); every other frame returns the
 * same placement, so a film still settling (or anything else live) never moves it. reset() forgets it.
 */
export function createFixedPlace() {
  let key = null;
  let p = null;
  return {
    get(k, compute) {
      if (p == null || k !== key) {
        const next = compute();
        if (next == null) return null; // not computable yet: try again next frame
        p = next;
        key = k;
      }
      return p;
    },
    reset() {
      key = null;
      p = null;
    },
    get key() { return key; },
  };
}

/**
 * The leader for a kept placement p to where the place is now (pt, panel pixels; the window does not
 * move, only the leader's dot end follows): from the window's side facing the point, or null when the
 * point is behind, outside the panel or under the window. A pinned window has none.
 */
export function liveLeader(p, pt, panelW, panelH) {
  if (!p || p.side === 'pinned' || !pt || pt.behind) return null;
  if (pt.x < 0 || pt.x > panelW || pt.y < 0 || pt.y > panelH) return null;
  return edgeLeader(p, pt);
}

/** Compass bearing (degrees) and distance (m) from one point to another (short distances). */
export function bearingTo(lat1, lon1, lat2, lon2) {
  const k = Math.cos(rad((lat1 + lat2) / 2));
  const e = rad(lon2 - lon1) * R * k;
  const n = rad(lat2 - lat1) * R;
  return { bearing: (deg(Math.atan2(e, n)) + 360) % 360, dist: Math.hypot(e, n) };
}

const angDiff = (a, b) => ((((b - a) % 360) + 540) % 360) - 180;

/**
 * The place in the street view: where its ground point falls in a w x h panel looking at compass
 * yaw with pitch (up +) and horizontal field of view hfov, from eye height eyeM. {x, y} in pixels
 * (possibly outside the panel), behind: the place is behind the viewer (more than 90 degrees off).
 */
export function streetAnchor({ yaw, pitch = 0, hfov, w, h, bearing, dist, eyeM = 2.5 }) {
  const d = angDiff(yaw, bearing);
  if (Math.abs(d) >= 90) return { x: d < 0 ? -w : 2 * w, y: h / 2, behind: Math.abs(d) > 135, off: d };
  const tx = Math.tan(rad(hfov) / 2);
  const ty = tx / (w / h);
  const x = w / 2 + (Math.tan(rad(d)) / tx) * (w / 2);
  const elev = -Math.atan2(eyeM, Math.max(1, dist)); // the ground under the place, seen from the eye
  const y = h / 2 - (Math.tan(elev - rad(pitch)) / ty) * (h / 2);
  return { x, y, behind: false, off: d };
}
