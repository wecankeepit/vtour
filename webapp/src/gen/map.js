// The New tour screen's map: MapLibre GL with OpenFreeMap's keyless style (attribution shown), the
// From and To pins, then the route line and the numbered candidate stops (filled when ticked).
// "Pick on map": the next click or tap sets that end (named by Photon's reverse lookup when it can).

import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';

export const STYLE_URL = 'https://tiles.openfreemap.org/styles/liberty';
const BALTIMORE = [-76.612, 39.29];

const div = (cls, text) => {
  const d = document.createElement('div');
  d.className = cls;
  if (text != null) d.textContent = String(text);
  return d;
};
const ok = (p) => p && Number.isFinite(+p.lat) && Number.isFinite(+p.lon);

async function reverseName(lat, lon) {
  const fallback = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  try {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 4000);
    const r = await fetch(`https://photon.komoot.io/reverse?lat=${lat.toFixed(6)}&lon=${lon.toFixed(6)}&limit=1&lang=en`, { signal: ctl.signal });
    clearTimeout(t);
    const p = (await r.json())?.features?.[0]?.properties;
    if (!p) return fallback;
    const name = p.name || [p.housenumber, p.street].filter(Boolean).join(' ');
    return [name, p.city].filter(Boolean).join(', ') || fallback;
  } catch {
    return fallback;
  }
}

export function createTourMap(container, { onMarker } = {}) {
  return new Promise((resolve, reject) => {
    let map;
    try {
      map = new maplibregl.Map({
        container, style: STYLE_URL, center: BALTIMORE, zoom: 12.5, attributionControl: { compact: false },
        dragRotate: false, pitchWithRotate: false, touchPitch: false, cooperativeGestures: false,
      });
    } catch (e) {
      reject(e);
      return;
    }
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
    const pins = { from: null, to: null };
    let candMarkers = [];
    let routeKey = '';
    let picking = null;
    let ready = false;
    const pending = [];
    const whenReady = (f) => (ready ? f() : pending.push(f));

    map.on('load', () => {
      map.addSource('route', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addLayer({ id: 'route-casing', type: 'line', source: 'route', paint: { 'line-color': '#ffffff', 'line-width': 8, 'line-opacity': 0.9 }, layout: { 'line-cap': 'round', 'line-join': 'round' } });
      map.addLayer({ id: 'route', type: 'line', source: 'route', paint: { 'line-color': '#eb6e19', 'line-width': 5 }, layout: { 'line-cap': 'round', 'line-join': 'round' } });
      ready = true;
      for (const f of pending.splice(0)) f();
      resolve(api);
    });
    map.on('error', (e) => {
      if (!ready) reject(e?.error || new Error('map error'));
    });
    map.on('click', async (e) => {
      if (!picking) return;
      const { end, cb } = picking;
      picking = null;
      map.getCanvas().style.cursor = '';
      const { lat, lng } = e.lngLat;
      cb({ text: await reverseName(lat, lng), lat: +lat.toFixed(7), lon: +lng.toFixed(7) });
      void end;
    });

    function pin(end, p) {
      if (!ok(p)) {
        pins[end]?.remove();
        pins[end] = null;
        return;
      }
      if (!pins[end]) pins[end] = new maplibregl.Marker({ element: div(`mpin ${end}`, end === 'from' ? 'A' : 'B') });
      pins[end].setLngLat([+p.lon, +p.lat]).addTo(map);
    }

    const api = {
      map,
      center() {
        const c = map.getCenter();
        return { lat: c.lat, lon: c.lng };
      },
      setEnds(from, to, fit = false) {
        whenReady(() => {
          pin('from', from);
          pin('to', to);
          if (!fit || routeKey) return;
          const pts = [from, to].filter(ok);
          if (pts.length === 2) {
            map.fitBounds([[Math.min(+from.lon, +to.lon), Math.min(+from.lat, +to.lat)], [Math.max(+from.lon, +to.lon), Math.max(+from.lat, +to.lat)]],
              { padding: 70, maxZoom: 16, duration: 400 });
          } else if (pts.length === 1) map.easeTo({ center: [+pts[0].lon, +pts[0].lat], zoom: Math.max(map.getZoom(), 14), duration: 400 });
        });
      },
      /** line: [{lat, lon}] or null; cands in route order; ticks: Set of ids. */
      setRoute(line, cands, ticks) {
        whenReady(() => {
          const coords = (line || []).filter(ok).map((p) => [+p.lon, +p.lat]);
          map.getSource('route').setData({ type: 'FeatureCollection', features: coords.length > 1 ? [{ type: 'Feature', geometry: { type: 'LineString', coordinates: coords }, properties: {} }] : [] });
          const mid = coords[Math.floor(coords.length / 2)];
          const key = coords.length ? `${coords.length}:${coords[0]}:${mid}:${coords[coords.length - 1]}` : '';
          if (key && key !== routeKey) {
            let w = 180; let s = 90; let e = -180; let n = -90;
            for (const [x, y] of coords) {
              w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y);
            }
            map.fitBounds([[w, s], [e, n]], { padding: 60, maxZoom: 17, duration: 500 });
          }
          routeKey = key;
          for (const m of candMarkers) m.remove();
          candMarkers = (cands || []).filter(ok).map((c, i) => {
            const d = div(`mcand${ticks?.has(c.id) ? ' on' : ''}`, i + 1);
            d.title = String(c.title || '');
            d.addEventListener('click', (ev) => {
              ev.stopPropagation();
              onMarker?.(c.id);
            });
            return new maplibregl.Marker({ element: d }).setLngLat([+c.lon, +c.lat]).addTo(map);
          });
        });
      },
      pick(end, cb) {
        if (picking) picking.cb(null);
        picking = { end, cb };
        map.getCanvas().style.cursor = 'crosshair';
      },
    };
  });
}
