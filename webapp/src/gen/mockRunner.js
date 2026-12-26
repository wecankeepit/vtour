// Dev only (vite dev with ?mockRunner=1; never in a production build: src/gen/store.js imports it
// behind import.meta.env.DEV): a stand-in for the PC's runner (engine/tourd.py) that answers a request
// with a canned route and candidate stops and walks the stages, waiting on approvals like the real
// one. ?mockRunner=offline: no heartbeat (the PC offline). ?mockRunner=fast: shorter waits (checks).
// The one Go (approval v1): &mockCase=hold holds the drone (its estimate past the stop) until a new Go;
// &mockCase=exceed sends the first Go back to the review with approvalExceeded.
// Area-first seeding (src/gen/seedstep.js): &mockCase=seed (no prompt, LA) or &mockCase=dinners (LA, dinners
// judged in part by Parallel) or &mockCase=stretched (LA, the live chooser's stretched 7-stop route) answer the stops with request.seed, candidates and alternatives from the dev
// fixtures (dev/seedstep-fixtures, made from the dry run by dev/make-seedstep-fixtures.mjs).

const FELL = 'fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk';
const R = 6371008.8;
const rad = (d) => (d * Math.PI) / 180;
const dist = (a, b) => {
  const k = Math.cos(rad((a.lat + b.lat) / 2));
  return Math.hypot(rad(b.lat - a.lat) * R, rad(b.lon - a.lon) * R * k);
};

const CANNED = [
  ['Broadway Market', 'market', 'Broadway Market, rebuilt in 2021, has stood on this square since 1786.'],
  ['Robert Long House', 'historic house', 'The oldest surviving urban residence in Baltimore (1765).'],
  ["Frederick Douglass–Isaac Myers Maritime Park", 'museum', 'On the site of the first Black-owned shipyard in the United States.'],
  ['Fell Street Pier', 'waterfront', 'The working waterfront where Fell’s Point began.'],
  ['St. Patrick Church', 'church', 'A parish founded in 1792, one of the oldest in Baltimore.'],
  ['Upper Fells Point rowhouses', 'architecture', 'A long run of Italianate formstone rowhouses.'],
  ['Patterson Park Observatory', 'landmark', 'The 1891 pagoda at the top of Hampstead Hill.'],
  ['Hampstead Hill earthworks', 'history', 'Where the city’s defenders dug in against the British in 1814.'],
  ['Patterson Park Boat Lake', 'park', 'A Victorian boat lake below the pagoda.'],
];

const STAGES = [
  ['route', 'Route'], ['stops', 'Stops'], ['rail', 'Rail along the route'], ['narration', 'Narration'],
  ['streetview', 'Street View panoramas'], ['places', 'Place labels'], ['clips', 'Generated clips'], ['drone', 'Drone flight'],
  ['package', 'Package'], ['upload', 'Upload'], ['library', 'Library'],
];

const iso = () => new Date().toISOString();

function canned(req) {
  const a = req.from?.lat != null ? { lat: req.from.lat, lon: req.from.lon } : { lat: 39.28354, lon: -76.59327 };
  let b = req.to?.lat != null ? { lat: req.to.lat, lon: req.to.lon } : { lat: 39.28986, lon: -76.57955 };
  if (dist(a, b) < 50) b = { lat: a.lat + 0.006, lon: a.lon + 0.012 };
  // East along a street, then north and east again: a plausible city route of 60 points.
  const mid = { lat: a.lat + (b.lat - a.lat) * 0.15, lon: a.lon + (b.lon - a.lon) * 0.6 };
  const line = [];
  for (let i = 0; i <= 59; i += 1) {
    const f = i / 59;
    const [p, q, g] = f < 0.5 ? [a, mid, f / 0.5] : [mid, b, (f - 0.5) / 0.5];
    line.push({ lat: +(p.lat + (q.lat - p.lat) * g).toFixed(6), lon: +(p.lon + (q.lon - p.lon) * g).toFixed(6) });
  }
  let len = 0;
  const S = [0];
  for (let i = 1; i < line.length; i += 1) S.push((len += dist(line[i - 1], line[i])));
  const k = Math.cos(rad(a.lat));
  const n = Math.min(CANNED.length, Math.max(3, (req.stopCount || 0) + 3));
  const cands = CANNED.slice(0, n).map(([title, kind, blurb], j) => {
    const f = (j + 0.6) / (n + 0.2);
    const i = Math.min(line.length - 1, Math.round(f * (line.length - 1)));
    const off = 25 + ((j * 37) % 90);
    const side = j % 2 ? 1 : -1;
    return {
      id: `c${j + 1}`, title, kind, blurb, s: Math.round(S[i]), offRouteM: off,
      lat: +(line[i].lat + (side * off) / R / (Math.PI / 180) * 0.7).toFixed(6),
      lon: +(line[i].lon + (side * off) / (R * k) / (Math.PI / 180) * 0.7).toFixed(6),
      source: 'wikipedia', sourceUrl: `https://en.wikipedia.org/wiki/${encodeURIComponent(title.replace(/ /g, '_'))}`,
      score: +(0.95 - j * 0.06).toFixed(2),
      why: req.prompt ? `Matches “${String(req.prompt).slice(0, 40)}${String(req.prompt).length > 40 ? '…' : ''}”: ${kind} on the way.` : `A ${kind} on the way.`,
    };
  });
  // ranker "grades" (dev only, no spend): canned letters, the model's "what" in blurb, the source's own
  // text kept beside it, and the rankerInfo line.
  const graded = req.ranker === 'grades';
  if (graded) {
    const G = ['AA', 'AB', '–B', 'BC', 'CD', 'F'];
    cands.forEach((c, j) => {
      c.sourceBlurb = c.blurb;
      c.blurb = j % 3 === 2 ? c.blurb : `What: ${c.title}, a ${c.kind} (mock summary).`;
      c.grades = G[j % G.length];
      c.whyFromModel = j % 4 !== 3;
    });
  }
  // A request in another language (dev only): every other title "translated" (a mock label), the
  // original kept beside it, as the PC writes them (title, titleOriginal, titleLang).
  if (req.lang && req.lang !== 'en') {
    cands.forEach((c, j) => {
      if (j % 2) return;
      c.titleOriginal = c.title;
      c.titleLang = 'en';
      c.title = `${c.title} [${req.lang}]`;
    });
  }
  // How the route would reach them (dev only): one with a large detour flagged before the build.
  if (cands[3]) {
    cands[3].detourEstM = 3200;
    cands[3].adds = 'adds about 3.2 km';
  }
  const ranked = [...cands].sort((x, y) => y.score - x.score).slice(0, req.stopCount || 0).map((c) => c.id);
  for (const c of cands) c.selected = ranked.includes(c.id);
  const lats = line.map((p) => p.lat);
  const lons = line.map((p) => p.lon);
  return {
    fromResolved: { ...a, displayName: req.from?.text || 'From', source: req.from?.lat != null ? 'given' : 'mock geocoder' },
    toResolved: { ...b, displayName: req.to?.text || 'To', source: req.to?.lat != null ? 'given' : 'mock geocoder' },
    route: { lengthM: Math.round(len), durationS: Math.round(len / 1.35), engine: 'mock', line, bbox: [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)] },
    candidates: cands,
    candidatesNote: 'Mock runner: canned stops along a canned route (dev only).',
    rankerInfo: graded ? { used: 'grades', asked: 'grades', usd: 0.03, fallback: null, model: 'mock-grader' } : { used: 'minilm', asked: req.ranker ?? null, usd: 0, fallback: null, model: null },
  };
}

/**
 * The mock review (dev only, no spend), in the runner's shape (engine/tourreview.py): Street View full
 * every 10 m and sparse (every 30 m, or wider to fit the month) shared across the three free pools in
 * the runner's order (dynamic Street View, then tiles with a daily stop, then lower-resolution static
 * images); clips 5 cents each, only with full; the drone at $1.15 an hour at the mode's speeds (Ride: 10
 * default, 15, 20, 25 m/s; Walk: 3), filmed at 60 or 30 fps, plus 20 min to set up; the PC's minutes.
 */
const POOLS_MOCK = (freeLeft) => ({
  dynamic: { used: 3500 - freeLeft, freeLeft, stopAt: 3500, perPano: 1, freePanos: freeLeft },
  tiles: { used: 0, freeLeft: 7665, stopAt: 7665, perPano: 3, freePanos: 2555, dayStop: 1095, freePanosToday: 365 },
  static: { used: 0, freeLeft: 1500, stopAt: 1500, perPano: 1, freePanos: 1500 },
});
const ORDER = ['dynamic', 'tiles', 'static'];
function planPools(n, pools) {
  const out = [];
  let left = n;
  for (const p of ORDER) {
    if (left <= 0) break;
    const k = Math.min(left, pools[p].freePanos);
    if (k > 0) {
      const st = { pool: p, panos: k };
      if (p === 'tiles') st.days = Math.ceil(k / Math.floor(pools.tiles.dayStop / pools.tiles.perPano));
      out.push(st);
      left -= k;
    }
  }
  return [out, left];
}
const MOCK_USD_H = 1.15;
function mockDrone(routeM, nStops, mode, v) {
  const flightS = routeM / v + nStops * 8 + 30;
  const flightMin = +(flightS / 60).toFixed(1);
  return { flightMin, usd: +(((flightMin + 20) / 60) * MOCK_USD_H).toFixed(2) };
}

export function mockReview(d, { freeLeft = 3476 } = {}) {
  const routeM = Math.round(d?.route?.lengthM || 1500);
  const nStops = (d?.selectedStopIds || []).length;
  const mode = d?.mode === 'ride' ? 'ride' : 'walk';
  const pools = POOLS_MOCK(freeLeft);
  const freePanos = ORDER.reduce((a, p) => a + pools[p].freePanos, 0);
  const full = Math.round(routeM / 10) + 1;
  const sparseM = Math.max(30, Math.ceil(routeM / (freePanos * 0.9) / 10) * 10);
  const sparse = Math.round(routeM / sparseM) + 1;
  const sv = (key, spacingM, panos) => {
    const [sources, left] = planPools(panos, pools);
    const dyn = sources.find((x) => x.pool === 'dynamic')?.panos || 0;
    return { key, spacingM, panos, newLoads: panos, withinFree: left === 0, overUsd: dyn + left > freeLeft ? +((dyn + left - freeLeft) * 0.007).toFixed(2) : 0, sources, beyondPools: left };
  };
  const speeds = mode === 'ride' ? [10, 15, 20, 25] : [3];
  const def = speeds[0];
  const d0 = mockDrone(routeM, nStops, mode, def);
  const cruiseChoices = speeds.map((v) => ({ cruiseMps: v, accelMps2: mode === 'ride' ? 1 : 0.5, ...mockDrone(routeM, nStops, mode, v), default: v === def }));
  const fps = mode === 'ride' ? 60 : 30;
  return {
    routeM,
    rough: true,
    allowance: { used: 3500 - freeLeft, freeLeft, stopAt: 3500, resetsOn: '2026-12-01', pools, freePanos },
    // Stops only (drone-led): about five panoramas at each stop, the drone film between them.
    streetview: [sv('full', 10, full), sv('sparse', sparseM, sparse),
      { ...sv('stops', null, Math.max(5, 5 * nStops)), requiresDrone: true,
        mapillary: { available: false, note: 'Mapillary photos are added between stops where they exist (mock: none looked up).' } }],
    clips: { count: full - 1, usd: +((full - 1) * 0.05).toFixed(2), onlyWith: ['full'] },
    drone: {
      ...d0, ratePerHourUsd: MOCK_USD_H, cruiseMps: def, accelMps2: cruiseChoices[0].accelMps2, fps, mode,
      note: `the chase path flies at ${def} m/s (${mode}), ${(d0.flightMin / 60).toFixed(1)} h of flying for ${(routeM / 1000).toFixed(1)} km in real time counting about 8 s at each stop, filmed at ${fps} fps, with about 20 min to set up; $${MOCK_USD_H.toFixed(2)}/h (mock figures, dev only)`,
      cruiseChoices,
      // &mockCase=accel: the runner's per-tour accelerate choice (engine/cloudrender.py review_fields), mock figures.
      ...(typeof location !== 'undefined' && new URLSearchParams(location.search).get('mockCase') === 'accel' ? { accelerate: mockAccelerate(d0.flightMin * 60 * fps) } : {}),
    },
    timeMin: { full: Math.round(full * 0.5), sparse: Math.round(sparse * 0.5), stops: Math.round(Math.max(5, 5 * nStops) * 0.5), clipsExtra: Math.round((full - 1) * 0.8), droneExtra: Math.ceil(d0.flightMin + 20) },
  };
}

/** review.drone.accelerate for a film of `frames` (dev only; the engine's estimate in miniature: 0.155 s a frame on the PC,
 * 0.184 on a rented one, 10 min to set up). */
export function mockAccelerate(frames) {
  const text = (sec) => { const m = Math.round(sec / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min` : `${m} min`; };
  const localS = frames * 0.155;
  const options = [1, 2, 3].map((n) => {
    const f0 = 600 / 0.155;
    const rate = 1 / 0.155 + n / 0.184;
    const t = 600 + (frames - f0) / rate;
    const usd = Math.round((n * t / 3600) * 0.35 * 1.3 * 100) / 100;
    return { key: `w${n}`, workers: n, finishS: Math.round(t), finishText: text(t), localS: Math.round(localS), localText: text(localS),
      speedup: Math.round((localS / t) * 100) / 100, usd, capUsd: Math.round(usd * 1.5 * 100) / 100, cloudSharePct: 50, sessions: 1, rootRequests: n };
  });
  return { available: true, local: { finishMin: Math.round(localS / 6) / 10, finishText: text(localS) }, rootRequests: { used: 40, left: 800, stop: 900 }, options };
}

/** The one-Go contract's review keys (dev only): review.stops and review.plan, from today's review. */
export function mockContract(d, rv, rb = mockRouteBuilt(d)) {
  const byId = new Map((d?.candidates || []).map((c) => [String(c.id), c]));
  const stops = (rb.stops || []).map((x) => {
    const c = byId.get(String(x.id)) || {};
    return { id: String(x.id), title: c.title || String(x.id), titleOriginal: c.titleOriginal, kind: c.kind || '', why: c.why || c.blurb || '',
      where: x.where, offRouteM: c.offRouteM ?? null, reachM: x.reachM, approach: x.approach, s: c.s ?? 0 };
  });
  const r2 = (x) => Math.round(x * 100) / 100;
  const droneUsd = rv.drone.usd;
  const sv = rv.streetview.map((x) => ({ key: x.key, newLoads: x.newLoads, withinFree: x.withinFree, overUsd: x.overUsd }));
  const over = (k) => sv.find((x) => x.key === k)?.overUsd || 0;
  const base = droneUsd + 2;
  return {
    stops,
    plan: {
      drone: { usd: droneUsd, stopUsd: r2(droneUsd * 1.3), flightMin: rv.drone.flightMin },
      streetview: sv,
      videos: { capUsd: 2.0 },
      grading: { spentUsd: d?.rankerInfo?.usd ?? 0.03, capUsd: 0.25 },
      clips: { usd: rv.clips.usd, count: rv.clips.count, onlyWith: ['full'], note: 'Clips need Street View all along the route (the full layout), so the total jumps (mock)' },
      inset: { km: +(rv.routeM / 1000).toFixed(1), perKm: 43, spacingM: 20, panos: Math.round((rv.routeM / 1000) * 43), pools: [{ pool: 'tiles', panos: Math.round((rv.routeM / 1000) * 43) }],
        days: 1, nextMonth: 0, usd: 0, note: 'free pools only; the tour is published without it and gains it when it is done (mock)', onlyWith: ['stops'] },
      totalUsd: { stops: r2(base + over('stops')), sparse: r2(base + over('sparse')), full: r2(base + over('full')), fullWithClips: r2(base + over('full') + rv.clips.usd) },
    },
  };
}

/** The route as built to reach the chosen stops (dev only): one on the route, one by a foot spur, one short. */
export function mockRouteBuilt(d) {
  const ids = d?.selectedStopIds || [];
  const len = Math.round((d?.route?.lengthM || 1500) + 280);
  const lines = [
    { approach: 'road', where: 'on the route', reachM: 4, spurM: 0, addedM: 0 },
    { approach: 'spur', where: 'a 140 m walk from the road, included', reachM: 0, spurM: 140, addedM: 280 },
    { approach: 'short', where: 'the tour stops 60 m short: no path closer', reachM: 60, spurM: 0, addedM: 0 },
  ];
  return { lengthM: len, directM: len - 280, addedM: 280, engine: 'mock', orderNote: 'Stops in route order (mock).',
    stops: ids.map((id, i) => ({ id, ...lines[i % lines.length] })) };
}

export function startMockRunner(st) {
  const q = new URLSearchParams(location.search).get('mockRunner') || '1';
  const mockCase = new URLSearchParams(location.search).get('mockCase') || '';
  let exceeded = false;
  const offline = q === 'offline';
  const T = q === 'fast' ? 0.4 : 1; // wait scale
  const wait = (s) => new Promise((r) => setTimeout(r, s * 1000 * T));
  const busy = new Set();
  const beat = () => {
    if (!offline) st._put('runners', 'pc', { host: 'mock (dev)', version: 'mock', at: iso(), graphhopper: true, overpass: true, busyWith: [...busy][0] || null });
  };
  beat();
  setInterval(beat, 5000);
  const get = (id) => st._get('tourRequests', id);
  const put = (id, patch) => {
    const d = get(id);
    if (!d) return null;
    const next = { ...d, ...patch, runner: { host: 'mock (dev)', version: 'mock', at: iso() } };
    st._put('tourRequests', id, next);
    return next;
  };
  const stage = (id, key, state, detail = '') => {
    const d = get(id);
    const stages = (d.stages || []).map((s) => (s.key === key ? { ...s, state, detail, ...(state === 'running' ? { startedAt: iso() } : {}), ...(['done', 'skipped', 'error'].includes(state) ? { finishedAt: iso() } : {}) } : s));
    return put(id, { stages });
  };

  async function candidates(id) {
    await wait(1.5); // the poll
    put(id, {});
    await wait(1.5);
    const d = get(id);
    if (!d || d.status !== 'candidates_requested') return;
    const fx = { seed: 'la-default', stretched: 'la-default-choice' }[mockCase];
    if (fx) {
      const f = await (await fetch(`/seed-step/${fx}.json`, { cache: 'no-cache' })).json();
      put(id, { seed: f.seed, candidates: f.candidates, alternatives: f.alternatives, defaultKey: f.defaultKey, status: 'candidates_ready' });
      return;
    }
    put(id, { ...canned(d), status: 'candidates_ready' });
  }

  // Review tour: what the tour would cost and take (dev: ?mockRunner=noreview never answers, as an
  // older runner would not).
  async function review(id) {
    await wait(1.5);
    put(id, { progress: { note: 'Counting panoramas along the route… (mock)' } });
    await wait(1.5);
    const d = get(id);
    if (!d || d.status !== 'review_requested') return;
    const rb = mockRouteBuilt(d);
    const rv = mockReview(d);
    put(id, { review: { ...rv, ...mockContract(d, rv, rb) }, routeBuilt: rb, status: 'review_ready', progress: null, approvalExceeded: null });
  }

  // Resume a cancelled request: the done stages are kept (the others back to pending) and the request
  // goes back to the review (or to the stop list, if it was cancelled before the stops were chosen).
  async function resume(id) {
    await wait(1.5);
    const d = get(id);
    if (!d || d.status !== 'resume_requested') return;
    const stages = (d.stages || []).map((s) => (s.state === 'done' ? s : { ...s, state: 'pending', detail: '', progress: null }));
    if (!(d.selectedStopIds || []).length) {
      put(id, { stages, status: 'candidates_ready', cancel: false });
      return;
    }
    put(id, { stages, status: 'review_requested', cancel: false, progress: { note: 'Resuming: counting what is left… (mock)' } });
    await wait(1.5);
    const dd = get(id);
    if (!dd || dd.status !== 'review_requested') return;
    const rb = mockRouteBuilt(dd);
    const rv = mockReview(dd);
    put(id, { review: { ...rv, ...mockContract(dd, rv, rb) }, routeBuilt: rb, status: 'review_ready', progress: null, approvalExceeded: null });
  }

  async function render(id) {
    await wait(1.5);
    const chosen = get(id)?.options || null; // what Start tour chose (absent: started without a review)
    const ap = get(id)?.approval?.v === 1 ? get(id).approval : null; // the one Go
    if (ap && mockCase === 'exceed' && !exceeded) {
      exceeded = true;
      const newUsd = Math.round((ap.totalUsd + 1.2) * 100) / 100;
      const rv = get(id).review;
      put(id, { status: 'review_ready', approvalExceeded: { approvedUsd: ap.totalUsd, newUsd },
        review: { ...rv, plan: { ...rv.plan, totalUsd: { ...rv.plan.totalUsd, stops: newUsd } } } });
      return;
    }
    if (chosen?.streetview === 'stops') put(id, { droneRequired: true }); // drone-led: its film is needed
    // A resumed request keeps the stages already done.
    const before = Object.fromEntries((get(id)?.stages || []).filter((s) => s.state === 'done').map((s) => [s.key, s]));
    let d = put(id, { status: 'estimating', stages: STAGES.map(([key, label]) => before[key] || { key, label, state: 'pending', detail: '' }) });
    await wait(1.5);
    const steps = Math.max(8, Math.round((d.route?.lengthM || 1500) / 13));
    const estimate = {
      panos: steps + 1, streetViewLoads: steps + 1, loadsLeftThisMonth: 4200, clips: steps, clipsUsd: +(steps * 0.05).toFixed(2),
      droneUsd: +(d.review?.drone?.usd ?? 4.2) * (mockCase === 'hold' ? 2 : 1), minutes: 35, notes: ['Mock estimate (dev only).'],
    };
    d = put(id, { estimate, status: 'rendering' });
    for (const [key] of STAGES) {
      if (key === 'places') continue; // after the library entry, as the runner does
      d = get(id);
      if (!d) return;
      if (before[key]) continue;
      if (d.cancel) {
        put(id, { status: 'cancelled' });
        return;
      }
      if ((key === 'clips' || key === 'drone') && chosen && !chosen[key]) {
        stage(id, key, 'skipped', 'not chosen');
        continue;
      }
      if (key === 'drone' && ap) {
        // The one Go: flown within the hard stop (queued first: it finishes by itself), else held for a new Go.
        for (;;) {
          d = get(id);
          if (!d || d.cancel) break;
          const a = d.approval;
          if (a.droneStopUsd >= estimate.droneUsd - 1e-9) {
            put(id, { status: 'waiting_for_flight', held: null });
            stage(id, 'drone', 'running', 'queued for AirGPU (mock)');
            await wait(5);
            put(id, { status: 'rendering' });
            stage(id, 'drone', 'done', 'film in (mock)');
            break;
          }
          if (d.status !== 'held') {
            put(id, { status: 'held', held: { reason: `the drone estimate ${'$'}${estimate.droneUsd.toFixed(2)} is past its hard stop ${'$'}${a.droneStopUsd.toFixed(2)} (mock)`, droneUsd: estimate.droneUsd } });
            stage(id, 'drone', 'blocked', 'held: past its hard stop');
          }
          await wait(1);
        }
        if (get(id)?.cancel) {
          put(id, { status: 'cancelled' });
          return;
        }
        continue;
      }
      if (key === 'clips' || key === 'drone') {
        const usd = key === 'clips' ? estimate.clipsUsd : estimate.droneUsd;
        for (;;) {
          d = get(id);
          if (!d || d.cancel) break;
          if ((d.skipStages || []).includes(key)) {
            stage(id, key, 'skipped', 'continued without');
            break;
          }
          if ((d.approvals?.[`${key}Usd`] ?? 0) >= usd) {
            put(id, { status: 'rendering' });
            stage(id, key, 'running', key === 'drone' ? 'mock: flown' : 'mock: generating');
            await wait(2);
            stage(id, key, 'done', key === 'clips' ? `${estimate.clips} clips (mock)` : 'film in (mock)');
            break;
          }
          if (d.status !== 'awaiting_approval') {
            put(id, { status: 'awaiting_approval' });
            stage(id, key, 'blocked', key === 'drone' ? `queued for the manager: needs your approval of $${usd.toFixed(2)}` : `needs your approval of $${usd.toFixed(2)}`);
          }
          await wait(1);
        }
        if (get(id)?.cancel) {
          put(id, { status: 'cancelled' });
          return;
        }
        continue;
      }
      stage(id, key, 'running');
      for (let p = 0; p <= 1; p += 0.5) {
        const dd = get(id);
        put(id, { stages: dd.stages.map((s) => (s.key === key ? { ...s, progress: p } : s)) });
        await wait(0.6);
      }
      stage(id, key, 'done', key === 'streetview' ? `${estimate.panos} panoramas (mock)` : '');
    }
    // After the library entry: the place labels, then the street inset's queue (drone-led only; the runner's
    // inset reports through the notes, captured from the free pools over the following runs).
    const droneLed = chosen?.streetview === 'stops';
    const est = Math.round(((get(id)?.route?.lengthM || 1500) / 1000) * 43);
    if (droneLed) {
      stage(id, 'places', 'running', 'gathering the place labels along the route');
      await wait(4);
      stage(id, 'places', 'done', '37 places (mock)');
    } else stage(id, 'places', 'skipped', 'only for a drone-led tour');
    // The request's notes and the library entry's (what the runner left out, and why).
    const base = ap ? [chosen?.clips ? null : 'clips: not chosen', 'videos not judged: spend cap (mock)'].filter(Boolean) : [];
    const withInset = (n) => (droneLed && n != null ? [...base, `street inset: ${n} of about ${est} panoramas, more daily`] : base);
    const setNotes = (notes) => {
      put(id, { notes });
      st._put('tours', FELL, { ...(st._get('tours', FELL) || { slug: FELL }), createdAt: iso(), notes });
    };
    const notes = withInset(0);
    put(id, { status: 'done', result: { slug: FELL, title: "Fell's Point to Patterson Park" }, ...(notes.length ? { notes } : {}) });
    if (notes.length) setNotes(notes);
    if (droneLed) {
      await wait(5);
      setNotes(withInset(Math.round(est / 2)));
      await wait(5);
      setNotes(withInset(null)); // complete: the tour is republished with it
    }
  }

  st._watchAll('tourRequests', (list) => {
    for (const d of list) {
      if (busy.has(d.id)) continue;
      const job = d.status === 'candidates_requested' ? candidates : d.status === 'go_requested' ? render
        : d.status === 'review_requested' && q !== 'noreview' ? review : d.status === 'resume_requested' ? resume : null;
      if (!job) continue;
      busy.add(d.id);
      beat();
      job(d.id).catch((e) => put(d.id, { status: 'error', error: { stage: 'mock', message: String(e?.message || e) } })).finally(() => {
        busy.delete(d.id);
        beat();
      });
    }
  });
}
