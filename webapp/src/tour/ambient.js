// Ambient place labels (the owner, 2026-11-22): the villages, peaks, churches and bays round about, labelled
// in the drone view and in the street inset, in the style of God's Eye View's world overlay labels (a dark
// card, a mono title and a grey detail line, a cyan accent, an anchor dot and leader).
//   ambient.json (worker3): {places: [{id, kind, kindLabel, title, titleOriginal?, titleLang?, description,
//     wikipedia: {lang, title, url, extract}, importance 0..1, ...}]}, by importance.
//   ambient-view.json (worker2): {places: [id...], dot: [[lat, lon, altEll]...] (the drone track's datum),
//     drone: {visible: [[placeIdx, t0, t1]...] (base-film seconds, by t0: inside the frame and not hidden; an
//     area's row may carry its own dot, [placeIdx, t0, t1, lat, lon, altEll]: a visible point of it in frame)},
//     panos: {inset: {<inset id>: [[placeIdx, bearingDeg, elevDeg, distM]...]}, stops: {<pano id>: [...]}}}
//     (trusted north only, sightline-tested).
// The drone view shows a place only inside its visible intervals at the base time of the frame shown,
// projected through that frame's pose; the inset at its bearing and elevation from the panorama shown,
// turning with the look. At most a budget of labels at once (fewer at speed), the most important and
// nearest first, none overlapping. Pure but for the canvas it draws on.

export const LABEL_STYLE = Object.freeze({
  background: 'rgba(4, 12, 16, 0.82)',
  border: 'rgba(190, 232, 242, 0.18)',
  title: 'rgba(232, 240, 244, 0.96)',
  detail: 'rgba(147, 161, 173, 0.92)',
  leader: 'rgba(147, 213, 228, 0.58)',
  accent: '#6be8ff',
  dotStroke: 'rgba(4, 12, 16, 0.96)',
  fontTitle: '600 12px "JetBrains Mono", ui-monospace, Menlo, Consolas, monospace',
  fontDetail: '500 10.5px "JetBrains Mono", ui-monospace, Menlo, Consolas, monospace',
  radius: 4,
  dotR: 3.2,
});
export const LABEL_BUDGET = 10; // on the drone view at once
export const INSET_BUDGET = 5; // on the street inset
const PAD = 6;
const CARD_H = 33;
const GAP = 9; // dot to card

/** How many labels at once at this speed (m/s): the full budget, fewer driving fast, the few most important flying. */
export function labelBudget(speed, full = LABEL_BUDGET) {
  const v = Math.abs(speed) || 0;
  if (v > 60) return Math.min(full, 3);
  if (v > 20) return Math.min(full, 6);
  return full;
}
/** The least importance shown at this speed (flying: only the most important). */
export const minImportance = (speed) => (Math.abs(speed) > 60 ? 0.55 : Math.abs(speed) > 20 ? 0.3 : 0);

/** The two files joined: {n, place(i) -> place or null, dot(i) -> [lat, lon, altEll] or null, visible, panos}. */
export function ambientIndex(amb, view) {
  const byId = new Map((amb?.places || []).filter((p) => p && p.id != null).map((p) => [String(p.id), p]));
  const ids = Array.isArray(view?.places) ? view.places.map(String) : [];
  const places = ids.map((id) => byId.get(id) || null);
  const dots = ids.map((_, i) => {
    const d = view?.dot?.[i];
    return Array.isArray(d) && d.every((x) => Number.isFinite(+x)) ? d.map(Number) : null;
  });
  const rowDot = (r) => (r.length >= 6 && [r[3], r[4], r[5]].every((x) => Number.isFinite(+x)) ? [+r[3], +r[4], +r[5]] : null);
  const visible = (view?.drone?.visible || []).filter((r) => Array.isArray(r) && places[r[0]] && (rowDot(r) || dots[r[0]]))
    .map((r) => ({ i: r[0], t0: +r[1], t1: +r[2], dot: rowDot(r) })).sort((a, b) => a.t0 - b.t0);
  const panos = new Map();
  for (const group of [view?.panos?.inset, view?.panos?.stops]) {
    for (const [id, rows] of Object.entries(group || {})) panos.set(String(id), (rows || []).filter((r) => Array.isArray(r) && places[r[0]]));
  }
  return { n: ids.length, place: (i) => places[i] ?? null, dot: (i) => dots[i] ?? null, visible, panos };
}

/**
 * The places visible in the drone frame at base-film time tb, each once: [{i, dot: [lat, lon, altEll]}],
 * the dot the row's own (an area's visible point in frame) or the place's.
 */
export function visibleAt(ix, tb) {
  const out = new Map();
  for (const r of ix.visible) {
    if (r.t0 > tb) break;
    if (tb <= r.t1 && !out.has(r.i)) out.set(r.i, r.dot || ix.dot(r.i));
  }
  return [...out].map(([i, dot]) => ({ i, dot }));
}

const rad = (d) => (d * Math.PI) / 180;
/**
 * Where a direction (compass bearing, elevation, degrees) falls in a perspective view looking at yaw,
 * pitch with these fields of view, w x h pixels: {x, y}, or null behind or outside the view.
 */
export function viewPoint(bearing, elev, { yaw, pitch = 0, hfov, vfov, w, h }) {
  const d = [Math.sin(rad(bearing)) * Math.cos(rad(elev)), Math.cos(rad(bearing)) * Math.cos(rad(elev)), Math.sin(rad(elev))];
  const y = rad(yaw);
  const p = rad(pitch);
  const f = [Math.sin(y) * Math.cos(p), Math.cos(y) * Math.cos(p), Math.sin(p)];
  const r = [Math.cos(y), -Math.sin(y), 0];
  const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  const z = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
  if (z <= 0.05) return null;
  const sx = (d[0] * r[0] + d[1] * r[1] + d[2] * r[2]) / z / Math.tan(rad(hfov) / 2);
  const sy = (d[0] * u[0] + d[1] * u[1] + d[2] * u[2]) / z / Math.tan(rad(vfov) / 2);
  if (Math.abs(sx) > 1 || Math.abs(sy) > 1) return null;
  return { x: (w / 2) * (1 + sx), y: (h / 2) * (1 - sy) };
}

const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** A title cut with an ellipsis to fit maxW pixels (measure(text, font) -> width). */
export function fitText(text, maxW, font, measure) {
  if (measure(text, font) <= maxW) return text;
  let lo = 0;
  let hi = text.length;
  while (hi - lo > 1) {
    const m = (lo + hi) >> 1;
    if (measure(`${text.slice(0, m).trimEnd()}…`, font) <= maxW) lo = m;
    else hi = m;
  }
  return `${text.slice(0, Math.max(1, lo)).trimEnd()}…`;
}
export const STACK_LEVELS = 6; // cards stack up to this many deep above or below their dots
// Each label's own accent (the card's bar, its leader and the ring round its dot), so a card's dot is never
// in doubt; God's Eye View's cyan first.
export const ACCENTS = ['#6be8ff', '#ffd166', '#9be564', '#ff8fab', '#c3a6ff', '#ffb38a', '#7ee0c3', '#f4a6ff', '#8fb8ff', '#e6ee7a', '#ff9e7a', '#b2f0ff'];
export const ACCENT_KEEP_MS = 2000;
export const INSET_GRACE_MS = 300; // a place leaves the inset this long after the drone view stops labelling it

/**
 * The inset labels only what the drone view labels (the owner, 2026-11-22: the inset's dots a matching subset
 * of the drone view's). noteDrone(placed, now) after the drone view's labels are placed; allows(i, now):
 * whether place i was labelled there within the last graceMs (a frame or two's drop does not flicker the
 * inset); one never labelled there is never allowed.
 */
export function createInsetGate({ graceMs = INSET_GRACE_MS } = {}) {
  const seen = new Map(); // place -> last time the drone view labelled it
  return {
    noteDrone(placed, now) {
      for (const p of placed) seen.set(p.i, now);
    },
    allows(i, now) {
      const t = seen.get(i);
      return t != null && now - t <= graceMs;
    },
  };
} // a place's colour is kept this long after it leaves both views

/**
 * One colour per place across both views (the owner, 2026-11-22: the same place was cyan in the inset and
 * green in the drone view): assign(placed, now) gives each label (keyed by its place index) the colour its
 * place already has while it stays shown in either view; a place new to the screen takes the first colour not
 * held by any place shown in the last ACCENT_KEEP_MS (the union of both views), the new ones taken left to
 * right. A place unseen for ACCENT_KEEP_MS gives its colour back. Colours never change while a place stays.
 */
export function createAccentKeeper(palette = ACCENTS, { keepMs = ACCENT_KEEP_MS } = {}) {
  const byId = new Map(); // place -> {accent, seen}
  return {
    assign(placed, now) {
      for (const [id, e] of byId) if (now - e.seen > keepMs) byId.delete(id);
      for (const p of [...placed].sort((a, b) => a.x - b.x)) {
        let e = byId.get(p.i);
        if (!e) {
          const used = new Map();
          for (const x of byId.values()) used.set(x.accent, (used.get(x.accent) || 0) + 1);
          // The first free colour; with every colour held, the least used.
          const accent = palette.find((a) => !used.has(a)) || [...palette].sort((a, b) => (used.get(a) || 0) - (used.get(b) || 0))[0];
          e = { accent, seen: now };
          byId.set(p.i, e);
        }
        e.seen = now;
        p.accent = e.accent;
      }
      return placed;
    },
    colorOf: (i) => byId.get(i)?.accent ?? null,
  };
}
const MIN_CARD_W = 84;
const distToBox = (px, py, r) => Math.hypot(Math.max(r.x - px, 0, px - r.x - r.w), Math.max(r.y - py, 0, py - r.y - r.h));
/** Where a dot's leader meets its card: the card's point nearest the dot. */
export const attachPoint = (px, py, r) => [Math.max(r.x, Math.min(r.x + r.w, px)), Math.max(r.y, Math.min(r.y + r.h, py))];
const cross = (ax, ay, bx, by, cx, cy) => (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
/** Whether segments p1-p2 and p3-p4 cross (touching ends do not count). */
function segmentsCross(p1, p2, p3, p4) {
  const d1 = cross(p3[0], p3[1], p4[0], p4[1], p1[0], p1[1]);
  const d2 = cross(p3[0], p3[1], p4[0], p4[1], p2[0], p2[1]);
  const d3 = cross(p1[0], p1[1], p2[0], p2[1], p3[0], p3[1]);
  const d4 = cross(p1[0], p1[1], p2[0], p2[1], p4[0], p4[1]);
  return d1 * d2 < -1e-9 && d3 * d4 < -1e-9;
}
/** Whether segment a-b passes through rect r (its inside, shrunk by 1 px). */
function segmentThroughRect(a, b, r) {
  const R = { x: r.x + 1, y: r.y + 1, w: r.w - 2, h: r.h - 2 };
  const inside = (p) => p[0] > R.x && p[0] < R.x + R.w && p[1] > R.y && p[1] < R.y + R.h;
  if (inside(a) || inside(b)) return true;
  const c = [[R.x, R.y], [R.x + R.w, R.y], [R.x + R.w, R.y + R.h], [R.x, R.y + R.h]];
  return c.some((p, k) => segmentsCross(a, b, p, c[(k + 1) % 4]));
}

/**
 * Choose and place labels: cands [{i, x, y, importance, dist, title, detail}] (x, y the dot in pixels),
 * the panel w x h, measure(text, font) -> width; avoid: rects no card covers; dotAvoid: rects where a dot is
 * hidden (its place gets no label). The most important first (nearer ones a little ahead), at
 * most budget. Each card goes on its dot's own side (right of it, or left near the panel's right edge),
 * stacked above or below it when the spot is taken before it tries the other side, cut narrower to fit that
 * side when it must; it never covers another card, a shown dot or an avoid rect, it is always nearer its own
 * dot than any other shown dot, the cards keep the left-to-right order of their dots (where each leader meets
 * its card) and no leader crosses another or runs through another card (the owner, 2026-11-22). A place is left out only when no spot is left, and the next most important then takes its
 * place. A title too wide is cut with an ellipsis (the place's card has it whole). Returns [{...cand, title,
 * detail (as drawn), box: {x, y, w, h}, accent}].
 */
export function placeLabels(cands, { w, h, budget = LABEL_BUDGET, measure, avoid = [], dotAvoid = avoid, minImp = 0 }) {
  const score = (c) => c.importance + 0.2 / (1 + (c.dist || 0) / 1500);
  const list = cands.filter((c) => c.importance >= minImp && c.x >= 2 && c.x <= w - 2 && c.y >= 2 && c.y <= h - 2)
    .sort((a, b) => score(b) - score(a));
  const dotBox = (c) => ({ x: c.x - 6, y: c.y - 6, w: 12, h: 12 });
  const maxCardW = Math.max(60, Math.min(260, w * 0.6, w - 8)); // a small panel's cards stay small
  // A dot under the HUD, the top bar, the minimap or the inset (dotAvoid) is hidden: no label for it.
  const hidden = (c) => dotAvoid.some((r) => overlaps(dotBox(c), r)) || avoid.some((r) => overlaps(dotBox(c), r));
  const visible = list.filter((c) => !hidden(c));
  const chosen = visible.slice(0, budget);
  let next = chosen.length;
  const placed = [];
  const sizeFor = (c, maxW) => {
    const title = fitText(c.title, maxW - PAD * 2 - 3, LABEL_STYLE.fontTitle, measure);
    const detail = c.detail ? fitText(c.detail, maxW - PAD * 2 - 3, LABEL_STYLE.fontDetail, measure) : '';
    const cw = Math.ceil(Math.max(measure(title, LABEL_STYLE.fontTitle), detail ? measure(detail, LABEL_STYLE.fontDetail) : 0)) + PAD * 2 + 3;
    return { title, detail, cw, ch: detail ? CARD_H : 20 };
  };
  for (let q = 0; q < chosen.length && placed.length < budget; q += 1) {
    const c = chosen[q];
    const others = chosen.filter((o) => o !== c);
    const free = (b) => {
      if (b.x < 2 || b.y < 2 || b.x + b.w > w - 2 || b.y + b.h > h - 2) return false;
      if (avoid.some((r) => overlaps(b, r)) || placed.some((p) => overlaps(b, p.box)) || others.some((o) => overlaps(b, dotBox(o)))) return false;
      // Nearer its own dot than any other shown dot (by a margin), so it reads as that dot's card.
      const own = distToBox(c.x, c.y, b);
      if (others.some((o) => distToBox(o.x, o.y, b) <= own + 6)) return false;
      // The left-to-right order of the dots, read where each leader meets its card (cards differ in width,
      // so not by their centres), and no leader crossing another or running through another's card.
      const at = attachPoint(c.x, c.y, b);
      for (const p of placed) {
        const pa = attachPoint(p.x, p.y, p.box);
        if (Math.abs(p.x - c.x) > 0.5 && (p.x - c.x) * (pa[0] - at[0]) < 0) return false;
        if (segmentsCross([c.x, c.y], at, [p.x, p.y], pa)) return false;
        if (segmentThroughRect([c.x, c.y], at, p.box) || segmentThroughRect([p.x, p.y], pa, b)) return false;
      }
      return true;
    };
    // Its own side first: right of the dot, unless the dot is in the panel's right part.
    const pref = c.x + GAP + MIN_CARD_W <= w - 2 && c.x < w * 0.62 ? 'right' : 'left';
    let hit = null;
    for (const side of [pref, pref === 'right' ? 'left' : 'right']) {
      const room = Math.floor(side === 'right' ? w - 2 - (c.x + GAP) : c.x - GAP - 2); // whole pixels: a card's width is rounded up
      if (room < MIN_CARD_W) continue;
      const sz = sizeFor(c, Math.min(maxCardW, room));
      for (let k = 0; k <= STACK_LEVELS && !hit; k += 1) {
        for (const above of [true, false]) {
          const y = above ? c.y - GAP - sz.ch - k * (sz.ch + 4) : c.y + GAP + k * (sz.ch + 4);
          const x = side === 'right' ? c.x + GAP : c.x - GAP - sz.cw;
          const b = { x, y, w: sz.cw, h: sz.ch };
          if (free(b)) {
            hit = { ...sz, box: b };
            break;
          }
        }
      }
      if (hit) break;
    }
    if (!hit) {
      while (next < visible.length) {
        const o = visible[next];
        next += 1;
        if (!placed.some((p) => overlaps(dotBox(o), p.box))) {
          chosen.push(o);
          break;
        }
      }
      continue;
    }
    placed.push({ ...c, title: hit.title, detail: hit.detail, box: hit.box });
  }
  // Accents in left-to-right order of the dots (neighbours differ).
  [...placed].sort((a, b) => a.x - b.x).forEach((p, k) => { p.accent = ACCENTS[k % ACCENTS.length]; });
  return placed;
}

/** Draw placed labels (placeLabels) on ctx: leader, card, accent bar, title and detail, then the dot. */
export function drawLabels(ctx, placed, { alpha = 1 } = {}) {
  const S = LABEL_STYLE;
  ctx.save();
  ctx.globalAlpha = alpha;
  for (const p of placed) {
    const b = p.box;
    const acc = p.accent || S.accent;
    // The leader: from the dot to the nearest point of its card, in the card's accent over a dark halo.
    ctx.beginPath();
    ctx.moveTo(p.x, p.y);
    ctx.lineTo(Math.max(b.x, Math.min(b.x + b.w, p.x)), Math.max(b.y, Math.min(b.y + b.h, p.y)));
    ctx.lineCap = 'round';
    ctx.strokeStyle = 'rgba(4, 12, 16, 0.85)';
    ctx.lineWidth = 4;
    ctx.stroke();
    ctx.strokeStyle = acc;
    ctx.lineWidth = 1.75;
    ctx.stroke();
    ctx.beginPath();
    if (typeof ctx.roundRect === 'function') ctx.roundRect(b.x, b.y, b.w, b.h, S.radius);
    else ctx.rect(b.x, b.y, b.w, b.h);
    ctx.fillStyle = S.background;
    ctx.fill();
    ctx.strokeStyle = S.border;
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = acc;
    ctx.fillRect(b.x, b.y + 3, 3, Math.max(1, b.h - 6));
    ctx.textBaseline = 'alphabetic';
    ctx.font = S.fontTitle;
    ctx.fillStyle = S.title;
    ctx.fillText(p.title, b.x + PAD + 2, b.y + 14);
    if (p.detail) {
      ctx.font = S.fontDetail;
      ctx.fillStyle = S.detail;
      ctx.fillText(p.detail, b.x + PAD + 2, b.y + 27);
    }
  }
  for (const p of placed) {
    const acc = p.accent || S.accent;
    // The dot, and a ring round it in its card's accent (over a dark halo): which card is whose.
    ctx.beginPath();
    ctx.arc(p.x, p.y, 6.5, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(4, 12, 16, 0.85)';
    ctx.lineWidth = 3.5;
    ctx.stroke();
    ctx.strokeStyle = acc;
    ctx.lineWidth = 1.75;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(p.x, p.y, S.dotR, 0, Math.PI * 2);
    ctx.fillStyle = acc;
    ctx.fill();
    ctx.strokeStyle = S.dotStroke;
    ctx.lineWidth = 1;
    ctx.stroke();
  }
  ctx.restore();
}

/** The label placed under pixel (x, y): its dot (within 10 px) or its card; else null. */
export function labelAt(placed, x, y) {
  for (const p of placed) {
    const b = p.box;
    if (Math.hypot(p.x - x, p.y - y) <= 10 || (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h)) return p;
  }
  return null;
}

/** A Wikipedia link the card may open: https on a wikipedia.org host only. */
export function safeWikiUrl(u) {
  try {
    const url = new URL(String(u));
    return url.protocol === 'https:' && /(^|\.)wikipedia\.org$/.test(url.hostname) ? url.href : null;
  } catch {
    return null;
  }
}

/**
 * A place card's links out (the owner, 2026-11-22: every card has some): Wikipedia when the place has an article
 * (https wikipedia.org only), else Wikidata when it has an id (Q...); always Google Maps at its dot (a plain
 * search link, no key, nothing billed); OpenStreetMap when it has an element (node / way / relation).
 * dot: [lat, lon] (the place's dot, or an area's row dot). Returns [{label, href}].
 */
export function placeLinks(place, dot) {
  const out = [];
  const wiki = safeWikiUrl(place?.wikipedia?.url);
  if (wiki) out.push({ label: 'Wikipedia', href: wiki });
  else if (/^Q\d+$/.test(String(place?.wikidata ?? ''))) out.push({ label: 'Wikidata', href: `https://www.wikidata.org/wiki/${place.wikidata}` });
  const lat = +(dot?.[0] ?? place?.lat);
  const lon = +(dot?.[1] ?? place?.lon);
  if (Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
    out.push({ label: 'Google Maps', href: `https://www.google.com/maps/search/?api=1&query=${lat.toFixed(6)},${lon.toFixed(6)}` });
  }
  const osm = String(place?.osm ?? '').match(/^(node|way|relation)\/(\d+)$/);
  if (osm) out.push({ label: 'OpenStreetMap', href: `https://www.openstreetmap.org/${osm[1]}/${osm[2]}` });
  return out;
}
