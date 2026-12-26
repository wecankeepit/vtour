// Place suggestions as he types From and To: Photon (photon.komoot.io, OpenStreetMap data, keyless).
// Debounced (300 ms after the last keystroke), and at most one request in flight: text typed while one
// is out waits for it, then only the latest text is asked. Plain text is accepted as well (the PC
// geocodes it), so a failed or slow lookup never blocks the form.

export const PHOTON_URL = 'https://photon.komoot.io/api/';
export const DEBOUNCE_MS = 300;
export const MIN_CHARS = 3;

/** A Photon feature as a place: {text, detail, lat, lon}. */
export function toPlace(f) {
  const p = f?.properties || {};
  const c = f?.geometry?.coordinates;
  if (!Array.isArray(c) || !Number.isFinite(+c[0]) || !Number.isFinite(+c[1])) return null;
  const street = [p.housenumber, p.street].filter(Boolean).join(' ');
  const name = p.name || street || p.city || '';
  if (!name) return null;
  const detail = [p.name && street && street !== p.name ? street : null, p.city !== name ? p.city : null, p.state, p.country]
    .filter(Boolean).join(', ');
  return { text: detail ? `${name}, ${detail}` : name, name, detail, lat: +c[1], lon: +c[0] };
}

export function parse(json) {
  const out = [];
  const seen = new Set();
  for (const f of json?.features || []) {
    const pl = toPlace(f);
    if (!pl || seen.has(pl.text)) continue;
    seen.add(pl.text);
    out.push(pl);
  }
  return out;
}

export function photonQuery(text, bias) {
  const q = new URLSearchParams({ q: text, limit: '6', lang: 'en' });
  if (bias && Number.isFinite(bias.lat) && Number.isFinite(bias.lon)) {
    q.set('lat', bias.lat.toFixed(4));
    q.set('lon', bias.lon.toFixed(4));
  }
  return `${PHOTON_URL}?${q}`;
}

/**
 * input(text) as he types; onResults(text, places) for the latest text only. Injected fetch and
 * timers (tests). bias(): {lat, lon} to rank nearby places first (the map's centre), or null.
 */
export function createSuggester({ onResults, fetchJson = (u) => fetch(u).then((r) => r.json()), timers = globalThis, bias = () => null } = {}) {
  let timer = null;
  let inflight = false;
  let wanted = null; // the latest text not yet asked
  let lastAsked = null;
  const stats = { requests: 0, maxInflight: 0 };

  function ask() {
    if (inflight || wanted == null) return;
    const text = wanted;
    wanted = null;
    if (text === lastAsked) return;
    lastAsked = text;
    inflight = true;
    stats.requests += 1;
    stats.maxInflight = Math.max(stats.maxInflight, 1);
    Promise.resolve()
      .then(() => fetchJson(photonQuery(text, bias())))
      .then((j) => parse(j), () => [])
      .then((places) => {
        inflight = false;
        if (wanted == null || wanted === text) onResults?.(text, places); // still the latest
        ask();
      });
  }

  return {
    input(text) {
      const t = String(text || '').trim();
      if (timer) timers.clearTimeout(timer);
      timer = null;
      if (t.length < MIN_CHARS) {
        wanted = null;
        lastAsked = null;
        onResults?.(t, []);
        return;
      }
      timer = timers.setTimeout(() => {
        timer = null;
        wanted = t;
        ask();
      }, DEBOUNCE_MS);
    },
    cancel() {
      if (timer) timers.clearTimeout(timer);
      timer = null;
      wanted = null;
    },
    get inflight() { return inflight; },
    stats,
  };
}
