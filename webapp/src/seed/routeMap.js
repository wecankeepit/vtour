// A map of route choices (MapLibre with the wizard's keyless OpenFreeMap style, src/gen/map.js): the
// search area, A and B, every candidate as a dot sized and shaded by score (Atlas Obscura's ringed), and
// route choices as lines with numbered stops, one shown at a time (the others faint, or hidden). Hover or
// tap a dot or a stop for its card. Built for the seedlab review page; the wizard's stop step can use it
// later to pick one of three routes (setChoices + show + onShow).

import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { STYLE_URL } from '../gen/map.js';
import { fmtNum, fmtDur, fmtLen, lineOf } from './model.js';
import { EMPTY, areaGeo, candidatesGeo, choicesGeo } from './mapData.js';

const el = (tag, cls, text) => {
  const d = document.createElement(tag);
  if (cls) d.className = cls;
  if (text != null) d.textContent = String(text);
  return d;
};

/** A place's card (DOM, text only): name, kind, score, grade, the grader's why, blurb, source link. */
export function placeCard(c, extra = {}) {
  const box = el('div', 'sl-card');
  box.append(el('div', 'sl-card-title', c.name));
  const meta = [c.kind, c.group && c.group !== c.kind ? c.group : '', c.atlasObscura ? 'Atlas Obscura' : '', c.heritage ? 'heritage' : '',
    c.oneOfAKind === true ? 'one of a kind' : c.oneOfAKind === false ? 'a chain' : '', c.source].filter(Boolean).join(' · ');
  if (meta) box.append(el('div', 'sl-card-meta', meta));
  const nums = [
    c.score != null ? `score ${fmtNum(c.score)}` : '', c.grade ? `grade ${c.grade}` : '',
    c.rank != null ? `rank ${fmtNum(c.rank)}${c.freeRank != null && c.freeRank !== c.rank ? ` (free rank ${fmtNum(c.freeRank)})` : ''}` : '',
    c.relevance != null ? `relevance ${fmtNum(c.relevance)}` : '', c.notability != null ? `notability ${fmtNum(c.notability)}` : '',
    c.sitelinks != null ? `${fmtNum(c.sitelinks)} sitelinks` : '', c.detourM != null ? `detour ${fmtLen(c.detourM)}` : '',
    extra.addedS != null ? `adds ${fmtDur(extra.addedS)}` : '',
  ].filter(Boolean).join(' · ');
  if (nums) box.append(el('div', 'sl-card-nums', nums));
  const parts = c.parts ? Object.entries(c.parts).filter(([, v]) => v != null).map(([k, v]) => `${k} ${typeof v === 'number' ? fmtNum(v) : String(v).slice(0, 40)}`).join(' · ') : '';
  if (parts) box.append(el('div', 'sl-card-nums', `parts: ${parts}`));
  if (c.osm) box.append(el('div', 'sl-card-nums', `OSM: ${c.osm}`));
  if (c.why) box.append(el('div', 'sl-card-why', c.why));
  if (c.blurb) box.append(el('div', 'sl-card-blurb', c.blurb));
  const links = [...(c.sourceUrl ? [{ source: c.source || 'source', url: c.sourceUrl }] : []), ...(c.alsoIn || [])];
  if (links.length) {
    const row = el('div', 'sl-card-links');
    for (const x of links) {
      const a = el('a', 'sl-card-link', x.source || 'link');
      a.href = x.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      row.append(a);
    }
    box.append(row);
  }
  return box;
}

export function createRouteChoiceMap(container, { onShow } = {}) {
  return new Promise((resolve, reject) => {
    let map;
    try {
      map = new maplibregl.Map({ container, style: STYLE_URL, center: [0, 0], zoom: 2, attributionControl: { compact: false },
        dragRotate: false, pitchWithRotate: false, touchPitch: false });
    } catch (e) {
      reject(e);
      return;
    }
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
    let ready = false;
    const pending = [];
    const whenReady = (f) => (ready ? f() : pending.push(f));
    let cur = null; // the case
    let choices = [];
    let shownKey = null;
    let faint = true;
    let stopMarkers = [];
    let ends = [];
    const popup = new maplibregl.Popup({ closeButton: true, closeOnClick: false, focusAfterOpen: false, maxWidth: '340px', className: 'sl-pop', offset: 10 });
    let pinned = false;
    popup.on('close', () => { pinned = false; });

    function openCard(c, lngLat, { pin = false, extra = {} } = {}) {
      if (pinned && !pin) return;
      pinned = pin;
      popup.setLngLat(lngLat).setDOMContent(placeCard(c, extra)).addTo(map);
    }

    map.on('load', () => {
      map.addSource('area', { type: 'geojson', data: EMPTY });
      map.addLayer({ id: 'area-fill', type: 'fill', source: 'area', paint: { 'fill-color': '#eb6e19', 'fill-opacity': 0.05 } });
      map.addLayer({ id: 'area-line', type: 'line', source: 'area', paint: { 'line-color': '#eb6e19', 'line-width': 1.5, 'line-dasharray': [3, 2], 'line-opacity': 0.8 } });
      map.addSource('alts', { type: 'geojson', data: EMPTY });
      map.addLayer({ id: 'alts-faint', type: 'line', source: 'alts', paint: { 'line-color': ['get', 'color'], 'line-width': 3, 'line-opacity': 0.35 },
        layout: { 'line-cap': 'round', 'line-join': 'round' }, filter: ['==', 'key', ''] });
      map.addLayer({ id: 'alt-casing', type: 'line', source: 'alts', paint: { 'line-color': '#ffffff', 'line-width': 8, 'line-opacity': 0.9 },
        layout: { 'line-cap': 'round', 'line-join': 'round' }, filter: ['==', 'key', ''] });
      map.addLayer({ id: 'alt-shown', type: 'line', source: 'alts', paint: { 'line-color': ['get', 'color'], 'line-width': 5 },
        layout: { 'line-cap': 'round', 'line-join': 'round' }, filter: ['==', 'key', ''] });
      map.addSource('cands', { type: 'geojson', data: EMPTY });
      // The dots under the shown route's line (its casing first), over the faint ones.
      map.addLayer({ id: 'cands', type: 'circle', source: 'cands', paint: {
        // Small when zoomed out (thousands of dots stay apart), full size from street level.
        'circle-radius': ['interpolate', ['linear'], ['zoom'],
          8, ['interpolate', ['linear'], ['get', 'share'], 0, 1.2, 1, 5],
          11, ['interpolate', ['linear'], ['get', 'share'], 0, 2, 1, 8],
          14, ['interpolate', ['linear'], ['get', 'share'], 0, 3.5, 1, 12]],
        'circle-color': ['interpolate', ['linear'], ['get', 'share'], 0, '#8fa3b8', 0.5, '#f0b429', 1, '#d9480f'],
        'circle-opacity': 0.85,
        'circle-stroke-color': ['case', ['get', 'atlas'], '#7b2ff7', '#ffffff'],
        'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 8, ['case', ['get', 'atlas'], 1.5, 0.4], 12, ['case', ['get', 'atlas'], 3, 1]],
      } }, 'alt-casing');
      const byFeature = (f) => cur?.byId.get(f?.properties?.id);
      // Hover: the card is rebuilt only when the dot under the pointer changes (thousands of dots, a
      // mousemove each frame).
      let hoverId = null;
      map.on('mousemove', 'cands', (e) => {
        map.getCanvas().style.cursor = 'pointer';
        const c = byFeature(e.features?.[0]);
        if (!c || (c.id === hoverId && popup.isOpen())) return;
        hoverId = c.id;
        openCard(c, [c.lon, c.lat]);
      });
      map.on('mouseleave', 'cands', () => {
        map.getCanvas().style.cursor = '';
        hoverId = null;
        if (!pinned) popup.remove();
      });
      // A tap pins the card: the click, or on touch a short still touch (a browser may send no click after
      // the map's own touch handling), once.
      let lastTap = 0;
      map.on('click', 'cands', (e) => {
        if (performance.now() - lastTap < 700) return;
        const c = byFeature(e.features?.[0]);
        if (c) openCard(c, [c.lon, c.lat], { pin: true });
      });
      let touch0 = null;
      map.on('touchstart', 'cands', (e) => {
        touch0 = e.points?.length === 1 ? { x: e.point.x, y: e.point.y, t: performance.now(), f: e.features?.[0] } : null;
      });
      map.on('touchend', (e) => {
        const t = touch0;
        touch0 = null;
        if (!t || performance.now() - t.t > 500 || Math.hypot(e.point.x - t.x, e.point.y - t.y) > 10) return;
        const c = byFeature(t.f);
        if (!c) return;
        lastTap = performance.now();
        openCard(c, [c.lon, c.lat], { pin: true });
      });
      ready = true;
      for (const f of pending.splice(0)) f();
      resolve(api);
    });
    map.on('error', (e) => {
      if (!ready) reject(e?.error || new Error('map error'));
    });

    function fitTo(points) {
      let w = 180; let s = 90; let e = -180; let n = -90;
      for (const [x, y] of points) {
        w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y);
      }
      if (w <= e) map.fitBounds([[w, s], [e, n]], { padding: 40, maxZoom: 16, duration: 0 });
    }

    // The choice drawn for the shown one: itself, or the one it is the same as.
    const drawnOf = (key) => {
      const ch = choices.find((c) => c.key === key);
      return (ch?.sameAs && choices.find((c) => c.key === ch.drawKey)) || ch;
    };

    function drawStops() {
      for (const m of stopMarkers) m.remove();
      stopMarkers = [];
      const ch = drawnOf(shownKey);
      if (!ch) return;
      stopMarkers = ch.stops.map((s, i) => {
        const d = el('div', 'sl-stop', i + 1);
        d.style.background = ch.color;
        d.title = s.name;
        const card = s.candidate || { name: s.name, score: s.score, grade: s.grade };
        d.addEventListener('mouseenter', () => openCard(card, [s.lon, s.lat], { extra: { addedS: s.addedS } }));
        d.addEventListener('mouseleave', () => { if (!pinned) popup.remove(); });
        d.addEventListener('click', (ev) => {
          ev.stopPropagation();
          openCard(card, [s.lon, s.lat], { pin: true, extra: { addedS: s.addedS } });
        });
        return new maplibregl.Marker({ element: d }).setLngLat([s.lon, s.lat]).addTo(map);
      });
    }

    function applyShown() {
      const k = drawnOf(shownKey)?.key || '';
      map.setFilter('alt-shown', ['==', 'key', k]);
      map.setFilter('alt-casing', ['==', 'key', k]);
      map.setFilter('alts-faint', faint ? ['!=', 'key', k] : ['==', 'key', '__none__']);
      drawStops();
    }

    const api = {
      map,
      /** The case: area, ends and candidates. fit: frame the area (a new case; not when flipping a pair). */
      setCase(c, { fit = true } = {}) {
        whenReady(() => {
          cur = c;
          popup.remove();
          pinned = false;
          const ring = lineOf(c.area?.outline);
          map.getSource('area').setData(areaGeo(ring));
          map.getSource('cands').setData(candidatesGeo(c)); // the best drawn last, on top
          for (const m of ends) m.remove();
          ends = [['from', 'A', c.from], ['to', 'B', c.to]].filter(([, , p]) => p).map(([cls, t, p]) => {
            const d = el('div', `mpin ${cls}`, t);
            d.title = p.label || t;
            return new maplibregl.Marker({ element: d }).setLngLat([p.lon, p.lat]).addTo(map);
          });
          if (fit) {
            const pts = [...ring, ...[c.from, c.to].filter(Boolean).map((p) => [p.lon, p.lat])];
            if (!pts.length) for (const x of c.candidates) pts.push([x.lon, x.lat]);
            fitTo(pts);
          }
        });
      },
      /** The route choices ([{key, color, line, stops}], from model.caseOf). */
      setChoices(list) {
        whenReady(() => {
          choices = list || [];
          map.getSource('alts').setData(choicesGeo(choices));
          if (!choices.some((c) => c.key === shownKey)) shownKey = choices[0]?.key ?? null;
          applyShown();
        });
      },
      /** Show one choice (its line bold, its stops numbered); faint: the others' lines faint, else hidden. */
      show(key, { faint: f = faint } = {}) {
        whenReady(() => {
          shownKey = key;
          faint = f;
          applyShown();
          onShow?.(key);
        });
      },
      get shown() { return shownKey; },
      get faint() { return faint; },
      /** Centre on a stop and pin its card. */
      focus(stop) {
        whenReady(() => {
          map.easeTo({ center: [stop.lon, stop.lat], duration: 300 });
          openCard(stop.candidate || { name: stop.name, score: stop.score, grade: stop.grade }, [stop.lon, stop.lat], { pin: true, extra: { addedS: stop.addedS } });
        });
      },
      /** The candidate dots drawn (checks). */
      stats() {
        return { candidates: cur?.candidates.length ?? 0, choices: choices.map((c) => c.key), shown: shownKey, faint, stops: stopMarkers.length, popup: popup.isOpen() };
      },
    };
  });
}
