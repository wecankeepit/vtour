// The drone panel's clock: where in the MSFS bird's-eye film (its own 1x clock) the player is, given
// the player's route position s and, at a stop, how long it has stood there. The rule is
// engine/sbs.py's, made interactive:
//   - at a stop the drone plays that stop's dwell from its start, second for second, while the
//     viewer stands there (and holds its last dwell frame after);
//   - between two stops (and before the first / after the last) the drone shows the first frame that
//     has reached the player's place, so both reach every stop together whatever the speed or
//     direction (engine/sbs.py matches two films by fraction of distance instead; a player moves
//     freely, so it matches by place);
//   - the film's still stretches (title, credits) are never shown while moving.
// Distance on the drone side is the frame's view-centre s (column sView, engine/webexport.py) when
// the track has it: the camera flies 120 m up over its s looking ~200 m ahead, so syncing on sView
// shows the frame that looks at the player. Pure: build once, then droneTime() per frame.

// A film's dwell is used for a stop only when it was flown where the stop holds: its rows' route s
// within DWELL_MATCH_M of the stop's (the published Kardamyli film dwells where the panoramas were, 202
// to 684 m from where its stops hold). Otherwise the stop holds the film on the cruise frame whose
// view-centre is the stop's s (no orbit; the tourer in frame as when riding), and the misplaced dwell's
// rows (a pause in the film where the tour does not stop) are left out of the ride's mapping: riding past
// them the film jumps over them in one seek instead of racing through the orbit.
export const DWELL_MATCH_M = 20;

export function createDroneSync(track, playerStops, sMin, sMax) {
  const cols = Object.fromEntries(track.columns.map((c, j) => [c, j]));
  const rows = track.rows;
  const n = rows.length;
  const T = rows.map((r) => r[cols.t]);
  const sCol = cols.sView != null ? cols.sView : cols.s;
  const S = rows.map((r) => r[sCol]);
  const dwellCode = track.phases.indexOf('dwell');
  const dwells = new Map();
  for (let j = 0; j < n; j += 1) {
    const r = rows[j];
    if (r[cols.phase] !== dwellCode) continue;
    const st = r[cols.stop];
    const d = dwells.get(st);
    if (d && d.j1 === j) d.j1 = j + 1;
    else if (!d) dwells.set(st, { stop: st, j0: j, j1: j + 1 });
  }
  // Where the film starts and stops moving (on the camera's own s).
  const C = rows.map((r) => r[cols.s]);
  // Each dwell's route s (the median of its rows' s), and whether it is where its stop holds.
  const holdOf = new Map(playerStops.map((st) => [st.i, st.s]));
  const usable = new Map();
  const misplaced = new Map();
  const skip = new Uint8Array(n);
  for (const [st, d] of dwells) {
    const ss = C.slice(d.j0, d.j1).sort((a, b) => a - b);
    const at = ss[ss.length >> 1];
    const hold = holdOf.get(st);
    if (hold != null && Math.abs(at - hold) <= DWELL_MATCH_M) usable.set(st, { ...d, s: at });
    else {
      misplaced.set(st, { ...d, s: at, holdS: hold ?? null });
      for (let j = d.j0; j < d.j1; j += 1) skip[j] = 1;
    }
  }
  let jStart = 0;
  while (jStart < n - 1 && C[jStart] <= C[0] + 0.05) jStart += 1;
  jStart = Math.max(0, jStart - 1);
  let cmax = -Infinity;
  for (const c of C) cmax = Math.max(cmax, c);
  let jEnd = n - 1;
  while (jEnd > 0 && C[jEnd - 1] >= cmax - 0.05) jEnd -= 1;
  // Anchors: the route's ends and each stop's dwell; segments between consecutive anchors.
  const stops = [...playerStops].sort((a, b) => a.s - b.s);
  // The route's start: the frame whose view-centre reaches it (interpolated between the column's
  // steps), not the frame where the film starts to move. (Canton starts at s 5.6, the film's
  // camera at s 0: t 4.13 against about 6.5 for the place, a 2.8 s jump on the first step.)
  let j0 = jStart;
  for (let j = jStart; j < n - 1; j += 1) {
    if (S[j + 1] >= sMin) {
      if (S[j + 1] > sMin) {
        // Interpolate within the step: from where S[j]'s value began to where S[j + 1]'s does.
        let g = j;
        while (g > jStart && S[g - 1] === S[j]) g -= 1;
        const f = S[j + 1] > S[j] ? Math.max(0, (sMin - S[j]) / (S[j + 1] - S[j])) : 0;
        j0 = Math.round(g + f * (j + 1 - g));
      } else j0 = j + 1;
      break;
    }
  }
  const anchors = [{ ps: sMin, j: Math.max(jStart, j0) }];
  for (const st of stops) {
    const d = usable.get(st.i);
    if (d) anchors.push({ ps: st.s, j: d.j0, stop: st.i, j1: d.j1 });
  }
  anchors.push({ ps: sMax, j: jEnd });
  const segments = [];
  for (let k = 0; k < anchors.length - 1; k += 1) {
    const a = anchors[k];
    const b = anchors[k + 1];
    const ja = a.j1 != null ? a.j1 - 1 : a.j;
    const jb = Math.max(b.j, ja);
    // The segment's frames, without misplaced dwell rows (idx: their film frames), and the distance
    // covered at each, never going back.
    const idx = [];
    for (let j = ja; j <= jb; j += 1) if (!skip[j] || j === ja || j === jb) idx.push(j);
    const mono = new Float64Array(idx.length);
    for (let g = 0; g < idx.length; g += 1) mono[g] = Math.max(S[idx[g]], g > 0 ? mono[g - 1] : -Infinity);
    segments.push({ a, b, ja, jb, mono, idx });
  }

  // The view-centre column comes in steps (5 m of route held for 1.67 s of film on the chase films),
  // so "the first frame that reached s" is a staircase: walking, the film time stood still for seconds
  // and then jumped (the drone panel paused, then raced). Between two steps the frame is interpolated
  // instead: the step points (and the anchors) stay where they were, the time in between is continuous.
  function firstAtLeast(mono, x) {
    let lo = 0;
    let hi = mono.length - 1;
    while (lo < hi) {
      const m = (lo + hi) >> 1;
      if (mono[m] >= x) hi = m;
      else lo = m + 1;
    }
    return lo;
  }
  /** A fractional position over a segment's frames as a film frame: across left-out rows, a jump. */
  function toFrame(seg, g) {
    const { idx } = seg;
    const k = Math.max(0, Math.min(idx.length - 1, Math.floor(g)));
    const u = g - k;
    if (u <= 0 || k + 1 >= idx.length) return idx[k];
    const a = idx[k];
    const b = idx[k + 1];
    if (b - a === 1) return a + u;
    return u < 0.5 ? a : b; // left-out rows (a misplaced dwell) between them: jumped at the midpoint
  }
  function frameIn(seg, s) {
    // Within a segment: where the (view-centre) s reaches the player's s, as a fractional frame,
    // piecewise-linear through the segment's anchors and the column's step points, so it is
    // continuous everywhere (at the route's start and into each stop too: the view-centre stops
    // short of a stop while the camera creeps on, which used to snap to the dwell's start).
    const { a, b, mono } = seg;
    const last = mono.length - 1;
    if (s <= a.ps) return toFrame(seg, 0);
    if (s >= b.ps) return toFrame(seg, last);
    const reached = mono[last] >= s ? firstAtLeast(mono, s) : -1; // the first frame that reached s
    if (reached >= 0 && mono[reached] === s && s > a.ps) return toFrame(seg, reached);
    // The point below s: the step where the value just under s began (or the segment's start).
    let vA = a.ps;
    let gA = 0;
    const below = reached >= 0 ? reached - 1 : last;
    if (below >= 0 && mono[below] > a.ps) {
      vA = mono[below];
      gA = firstAtLeast(mono, vA);
    }
    // The point above: the step that reaches s (or the segment's end anchor).
    let vB = b.ps;
    let gB = last;
    if (reached >= 0 && mono[reached] < b.ps) {
      vB = mono[reached];
      gB = reached;
    }
    if (vB <= vA) return toFrame(seg, gB);
    return toFrame(seg, gA + ((s - vA) / (vB - vA)) * (gB - gA));
  }
  const timeAt = (f) => {
    const k = Math.floor(f);
    const u = f - k;
    return u > 0 && k + 1 < n ? T[k] + u * (T[k + 1] - T[k]) : T[k];
  };

  return {
    /** The film's dwells used for the player's stops (flown where they hold); misplaced: the others. */
    dwells: usable,
    misplaced,
    anchors,
    duration: n / track.fps,
    /** Drone film time (s) for player position s; at a stop (stop index) dwellT seconds into it. */
    droneTime(s, stop = null, dwellT = 0) {
      // A stop whose dwell was flown elsewhere: the frame for s itself (the caller's s is where it holds).
      if (stop != null && usable.has(stop)) {
        const d = usable.get(stop);
        const j = Math.min(d.j0 + Math.floor(dwellT * track.fps), d.j1 - 1);
        return T[j];
      }
      let k = 0;
      while (k < segments.length - 1 && s > segments[k].b.ps) k += 1;
      return timeAt(frameIn(segments[k], s));
    },
    /** The drone pose row at film time t (nearest frame). */
    poseAt(t) {
      const j = Math.max(0, Math.min(n - 1, Math.round(t * track.fps)));
      const r = rows[j];
      return { t: r[cols.t], s: r[cols.s], lat: r[cols.lat], lon: r[cols.lon], alt: r[cols.altEll], heading: r[cols.heading],
        pitch: r[cols.pitch], roll: r[cols.roll] };
    },
  };
}
