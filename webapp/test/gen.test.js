import assert from 'node:assert/strict';
import test from 'node:test';

import * as Req from '../src/gen/request.js';
import {
  phase, runnerStatus, pendingApprovals, summaryLine, initialTicks, ordered, estimateLines, travelS, approvalAtPress, detailUsd, mismatchLine,
} from '../src/gen/state.js';
import { createSuggester, parse, photonQuery, DEBOUNCE_MS } from '../src/gen/photon.js';
import { libraryList, setPath, createMemoryStore, BUILTIN_TOURS } from '../src/gen/store.js';
import { routeOf } from '../src/gen/route.js';
import { showThumb } from '../src/gen/screens.js';

const T0 = Date.parse('2026-11-12T06:00:00Z');
const iso = (dtS) => new Date(T0 + dtS * 1000).toISOString();
const FORM = { from: { text: "Fell's Point, Baltimore", lat: 39.2835, lon: -76.5933 }, to: { text: 'Patterson Park' }, mode: 'walk', prompt: 'Black history', stopCount: 5 };

// --- the request writer ------------------------------------------------------------------------

test('request: a new request is the contract v1 document, sent at once', () => {
  const d = Req.newRequest(FORM, T0);
  assert.deepEqual(Object.keys(d).sort(), ['cancel', 'createdAt', 'from', 'lang', 'mode', 'prompt', 'ranker', 'status', 'stopCount', 'to', 'updatedAt', 'v']);
  assert.equal(d.v, 1);
  assert.equal(d.status, 'candidates_requested');
  assert.equal(d.createdAt, '2026-11-12T06:00:00.000Z');
  assert.deepEqual(d.from, { text: "Fell's Point, Baltimore", lat: 39.2835, lon: -76.5933 });
  assert.deepEqual(d.to, { text: 'Patterson Park' }, 'plain text: the PC geocodes it');
  assert.equal(d.cancel, false);
  // Nothing nested as an array of arrays (Firestore rejects those).
  const nested = (x) => Array.isArray(x) ? x.some((y) => Array.isArray(y) || nested(y)) : x && typeof x === 'object' ? Object.values(x).some(nested) : false;
  assert.equal(nested(d), false);
});

test('request: lengths, ranges and types are checked before anything is written', () => {
  const bad = (f, re) => assert.throws(() => Req.newRequest({ ...FORM, ...f }, T0), (e) => e instanceof Req.RequestError && re.test(e.message));
  bad({ from: { text: '  ' } }, /From: type a place/);
  bad({ to: { text: 'x'.repeat(201) } }, /at most 200/);
  bad({ prompt: 'x'.repeat(2001) }, /at most 2000/);
  bad({ stopCount: 13 }, /0 to 12/);
  bad({ stopCount: 2.5 }, /0 to 12/);
  bad({ stopCount: '-1' }, /0 to 12/);
  bad({ mode: 'fly' }, /walk or ride/);
  bad({ from: { text: 'A', lat: 91, lon: 0 } }, /bad position/);
  bad({ from: { text: 'A', lat: 'x', lon: 0 } }, /bad position/);
  bad({ to: { text: 'B', lat: 39.2835, lon: -76.5933 } }, /same place/);
  assert.equal(Req.newRequest({ ...FORM, prompt: 'x'.repeat(2000) }, T0).prompt.length, 2000);
  assert.equal(Req.newRequest({ ...FORM, stopCount: '12' }, T0).stopCount, 12);
  assert.equal(Req.newRequest({ ...FORM, stopCount: undefined }, T0).stopCount, 5, 'default 5');
  // Control characters are dropped, newlines kept.
  assert.equal(Req.newRequest({ ...FORM, prompt: 'a\u0000b\r\nc' }, T0).prompt, 'ab\nc');
});

test('request: ask again, Go in route order, approve, continue without, cancel', () => {
  const a = Req.askAgain({ prompt: 'parks', stopCount: 3, mode: 'ride' }, T0);
  assert.deepEqual(a, { prompt: 'parks', stopCount: 3, status: 'candidates_requested', updatedAt: iso(0), mode: 'ride', ranker: 'grades', lang: 'en' });
  const cands = [{ id: 'c2', s: 900 }, { id: 'c1', s: 100 }, { id: 'c3', s: 400 }];
  assert.deepEqual(Req.go(cands, new Set(['c2', 'c1']), T0), { selectedStopIds: ['c1', 'c2'], status: 'go_requested', updatedAt: iso(0) });
  assert.deepEqual(Req.go(cands, [], T0).selectedStopIds, [], 'no stops is a tour too');
  assert.throws(() => Req.go(cands, ['zz'], T0), /Unknown stop/);
  // A Ride states the drone-led default (2026-11-21); a Walk sends no options, as before.
  assert.deepEqual(Req.go(cands, ['c1'], T0, 'ride').options, { streetview: 'stops', clips: false, drone: true });
  assert.equal('options' in Req.go(cands, ['c1'], T0, 'walk'), false);
  assert.deepEqual(Req.approve('clips', 6.004, T0), { 'approvals.clipsUsd': 6, updatedAt: iso(0) });
  assert.throws(() => Req.approve('clips', 0, T0), /between/);
  assert.throws(() => Req.approve('clips', 900, T0), /between/);
  assert.throws(() => Req.approve('narration', 1, T0), /Nothing to approve/);
  assert.deepEqual(Req.skip('drone', ['clips'], T0), { skipStages: ['clips', 'drone'], updatedAt: iso(0) });
  assert.deepEqual(Req.skip('drone', ['drone', 'evil'], T0).skipStages, ['drone']);
  assert.deepEqual(Req.cancel(T0), { cancel: true, updatedAt: iso(0) });
});

// --- state handling ----------------------------------------------------------------------------

test('state: the PC pill is online under 60 s since its heartbeat', () => {
  assert.equal(runnerStatus(null, T0).online, false);
  assert.equal(runnerStatus({ at: iso(-59) }, T0).online, true);
  const off = runnerStatus({ at: iso(-61) }, T0);
  assert.equal(off.online, false);
  assert.match(off.label, /PC offline \(last seen 61 s ago\)/);
  assert.equal(runnerStatus({ at: iso(-5), busyWith: 'r1' }, T0).label, 'PC online · busy');
});

test('state: phases through the request\'s life', () => {
  const on = { at: iso(-3) };
  assert.equal(phase(null, on, T0).phase, 'form');
  assert.equal(phase(null, null, T0).canSend, false, 'offline: the buttons say the PC must be on');
  const sent = { status: 'candidates_requested', updatedAt: iso(-2) };
  assert.equal(phase(sent, on, T0).phase, 'waiting');
  assert.match(phase(sent, on, T0).note, /Sent, waiting for the PC/);
  assert.match(phase({ ...sent, runner: { at: iso(-1) } }, on, T0).note, /finding the route/);
  assert.match(phase({ ...sent, updatedAt: iso(-40) }, on, T0).note, /has not picked it up/);
  assert.match(phase(sent, null, T0).note, /PC is off/);
  assert.equal(phase({ status: 'candidates_ready' }, on, T0).phase, 'candidates');
  const work = phase({ status: 'rendering', estimate: { clipsUsd: 6, droneUsd: 4.2 }, stages: [] }, on, T0);
  assert.equal(work.phase, 'working');
  assert.deepEqual(work.approvals.map((a) => a.stage), ['clips', 'drone']);
  assert.equal(phase({ status: 'rendering', cancel: true }, on, T0).note, 'Cancelling at the next stage…');
  assert.equal(phase({ status: 'done', result: { slug: 's', title: 'T' } }, on, T0).result.slug, 's');
  assert.equal(phase({ status: 'error', error: { stage: 'clips', message: 'boom' } }, on, T0).error.message, 'boom');
  assert.equal(phase({ status: 'cancelled' }, on, T0).phase, 'cancelled');
});

test('state: approvals are asked only for unapproved, unskipped, unfinished paid stages', () => {
  const e = { clipsUsd: 6, droneUsd: 4.2 };
  assert.deepEqual(pendingApprovals({ estimate: e }).map((a) => [a.stage, a.usd]), [['clips', 6], ['drone', 4.2]]);
  assert.deepEqual(pendingApprovals({ estimate: e, approvals: { clipsUsd: 6 } }).map((a) => a.stage), ['drone']);
  assert.deepEqual(pendingApprovals({ estimate: e, approvals: { clipsUsd: 5 } }).map((a) => a.stage), ['clips', 'drone'], 'less than the estimate');
  assert.deepEqual(pendingApprovals({ estimate: e, skipStages: ['drone'] }).map((a) => a.stage), ['clips']);
  assert.deepEqual(pendingApprovals({ estimate: e, stages: [{ key: 'clips', state: 'done' }] }).map((a) => a.stage), ['drone']);
  assert.deepEqual(pendingApprovals({ estimate: { clipsUsd: 0, droneUsd: 0 } }), [], 'nothing paid');
  assert.deepEqual(pendingApprovals({}), []);
});

test('state: candidates in route order, the PC\'s ticks, the summary line, the estimate', () => {
  const req = { mode: 'walk', stopCount: 2, route: { lengthM: 1600, durationS: 1200 },
    candidates: [{ id: 'b', s: 800 }, { id: 'a', s: 100, selected: true }, { id: 'c', s: 1200, selected: true }] };
  assert.deepEqual(ordered(req.candidates).map((c) => c.id), ['a', 'b', 'c']);
  assert.deepEqual([...initialTicks(req)], ['a', 'c']);
  assert.deepEqual([...initialTicks({ ...req, candidates: req.candidates.map((c) => ({ ...c, selected: false })) })], ['a', 'b'], 'none proposed: the first stopCount');
  assert.equal(summaryLine(req, new Set(['a', 'c', 'zz'])), '1.6 km · 20 min walking · 2 of 3 stops ticked');
  assert.equal(travelS({ lengthM: 1800 }, 'ride'), 300);
  const lines = estimateLines({ panos: 120, streetViewLoads: 120, loadsLeftThisMonth: 100, clips: 119, clipsUsd: 5.95, droneUsd: 4.2, minutes: 35, notes: ['n'] });
  assert.ok(lines.some((l) => l.warn && /more than the free/.test(l.value)), 'over the free loads: said');
  assert.ok(lines.some((l) => l.value === '119 clips · $5.95'));
  assert.ok(lines.some((l) => l.value === '$4.20 · flown by the manager'));
});

// --- suggestions -------------------------------------------------------------------------------

function fakeTimers() {
  let t = 0;
  let id = 0;
  const q = new Map();
  return {
    setTimeout: (f, ms) => { id += 1; q.set(id, { f, at: t + ms }); return id; },
    clearTimeout: (k) => q.delete(k),
    advance(ms) {
      t += ms;
      for (const [k, x] of [...q]) if (x.at <= t) { q.delete(k); x.f(); }
    },
  };
}
const flush = () => new Promise((r) => setImmediate(r));

test('photon: debounced 300 ms, one request in flight, only the latest text answered', async () => {
  const timers = fakeTimers();
  const calls = [];
  const answers = [];
  let release = [];
  const fetchJson = (u) => { calls.push(new URL(u).searchParams.get('q')); return new Promise((r) => release.push(() => r({ features: [] }))); };
  const s = createSuggester({ timers, fetchJson, onResults: (t) => answers.push(t) });
  s.input('Fe');
  timers.advance(1000);
  assert.deepEqual(calls, [], 'under 3 characters: no request');
  s.input('Fel');
  timers.advance(100);
  s.input('Fell');
  timers.advance(DEBOUNCE_MS - 1);
  await flush();
  assert.deepEqual(calls, []);
  timers.advance(1);
  await flush();
  assert.deepEqual(calls, ['Fell'], 'one request, 300 ms after the last key');
  s.input('Fells');
  timers.advance(DEBOUNCE_MS);
  s.input('Fells P');
  timers.advance(DEBOUNCE_MS);
  await flush();
  assert.deepEqual(calls, ['Fell'], 'still one in flight');
  release.shift()();
  await flush();
  await flush();
  assert.deepEqual(calls, ['Fell', 'Fells P'], 'then only the latest text');
  assert.deepEqual(answers.filter((a) => a.length >= 3), [], 'the stale answer is dropped');
  release.shift()();
  await flush();
  await flush();
  assert.deepEqual(answers.filter((a) => a.length >= 3), ['Fells P']);
  assert.equal(s.stats.maxInflight, 1);
  release = [];
});

test('photon: features become places; the query is biased to the map', () => {
  const places = parse({ features: [
    { geometry: { coordinates: [-76.59, 39.28] }, properties: { name: 'Broadway Market', street: 'Broadway', housenumber: '1640', city: 'Baltimore', state: 'Maryland', country: 'United States' } },
    { geometry: { coordinates: [-76.59, 39.28] }, properties: { name: 'Broadway Market', street: 'Broadway', housenumber: '1640', city: 'Baltimore', state: 'Maryland', country: 'United States' } },
    { geometry: { coordinates: [-76.6, 39.29] }, properties: { housenumber: '10', street: 'Light Street', city: 'Baltimore' } },
    { geometry: { coordinates: ['x', 1] }, properties: { name: 'bad' } },
  ] });
  assert.equal(places.length, 2, 'duplicates and bad coordinates dropped');
  assert.deepEqual(places[0], { text: 'Broadway Market, 1640 Broadway, Baltimore, Maryland, United States', name: 'Broadway Market',
    detail: '1640 Broadway, Baltimore, Maryland, United States', lat: 39.28, lon: -76.59 });
  assert.equal(places[1].name, '10 Light Street');
  const u = new URL(photonQuery('Fell', { lat: 39.29, lon: -76.61 }));
  assert.equal(u.host, 'photon.komoot.io');
  assert.equal(u.searchParams.get('lat'), '39.2900');
});

// --- the store, the library and the routes -----------------------------------------------------

test('library: Mount Vernon is there before its tours/ document; documents win; newest first', () => {
  assert.deepEqual(libraryList([]).map((t) => t.slug), [BUILTIN_TOURS[0].slug]);
  const l = libraryList([{ slug: 'fell', createdAt: '2026-11-12' }, { slug: BUILTIN_TOURS[0].slug, title: 'From Firestore', createdAt: '2026-11-10' }, { title: 'no slug' }]);
  assert.deepEqual(l.map((t) => t.slug), ['fell', BUILTIN_TOURS[0].slug]);
  assert.equal(l[1].title, 'From Firestore');
  assert.equal(l[1].thumb, `tours/${BUILTIN_TOURS[0].slug}/thumb.jpg`, 'what the document lacks (its thumb) comes from the built-in entry');
  assert.equal(libraryList([{ slug: BUILTIN_TOURS[0].slug, thumb: 'tours/x/own.jpg' }])[0].thumb, 'tours/x/own.jpg', 'its own thumb wins');
});

test('memory store: requests, dotted updates and listeners (the dev stand-in for Firestore)', async () => {
  const o = {};
  setPath(o, 'approvals.clipsUsd', 6);
  assert.deepEqual(o, { approvals: { clipsUsd: 6 } });
  const st = createMemoryStore({ tours: { a: { slug: 'a' } } }, { persist: false });
  const seen = [];
  const id = await st.createRequest(Req.newRequest(FORM, T0));
  st.watchRequest(id, (d) => seen.push(d?.status));
  await flush();
  await st.updateRequest(id, Req.approve('drone', 4.2, T0));
  assert.equal(st._get('tourRequests', id).approvals.droneUsd, 4.2);
  await st.updateRequest(id, Req.go([], [], T0));
  assert.deepEqual(seen, ['candidates_requested', 'candidates_requested', 'go_requested']);
  const tours = [];
  st.watchTours((l) => tours.push(l.map((t) => t.slug)));
  await flush();
  assert.deepEqual(tours, [['a']]);
});

test('routes: #library, #new and #new/<id>, else the player', () => {
  assert.deepEqual(routeOf('#library'), { screen: 'library' });
  assert.deepEqual(routeOf('#new'), { screen: 'newtour', id: null });
  assert.deepEqual(routeOf('#new/abc123'), { screen: 'newtour', id: 'abc123' });
  assert.deepEqual(routeOf(''), { screen: 'app' });
  assert.deepEqual(routeOf('#play'), { screen: 'app' });
});

test('dev Firestore proxy: dotted patches become nested fields with their mask; no nested arrays', async () => {
  const { patchBody, enc, dec } = await import('../dev/firestore-proxy.mjs');
  const b = patchBody({ 'approvals.clipsUsd': 6, updatedAt: 'x' });
  assert.deepEqual(b.mask, ['approvals.clipsUsd', 'updatedAt']);
  assert.deepEqual(b.fields.approvals, { mapValue: { fields: { clipsUsd: { integerValue: '6' } } } });
  assert.deepEqual(dec(enc({ a: [1, 2.5, 'x', null, true], m: { k: 'v' } })), { a: [1, 2.5, 'x', null, true], m: { k: 'v' } });
  assert.throws(() => enc([[1, 2]]), /arrays cannot hold arrays/);
});

test('library thumbs: a Storage download URL is used exactly as given and shown once loaded (re-encoding it got a 403)', () => {
  const made = [];
  class FakeImg { constructor() { made.push(this); } }
  const kids = [];
  const box = { replaceChildren: (...k) => kids.splice(0, kids.length, ...k), classList: { add() {} } };
  const u = 'https://firebasestorage.googleapis.com/v0/b/your-project-id.firebasestorage.app/o/tours%2Ffell%2Fthumb.jpg?alt=media&token=abc';
  const im = showThumb(box, u, { alt: 'Fell', Img: FakeImg });
  assert.equal(im.src, u, 'not re-encoded (tours%252F... is a different object)');
  assert.equal(kids.length, 0, 'nothing shown before it loads (the gradient stays)');
  im.onload();
  assert.deepEqual(kids, [im], 'the loaded image itself goes into the card');
  assert.equal(showThumb(box, null, { Img: FakeImg }), null);
  assert.equal(made.length, 1);
});

test('approvals: the amount is what the PC asks for (Canton: the estimate said $8.60, the stage $7.40)', () => {
  // The document still held tourd's rough first estimate; the clips stage asked for tourgen's.
  const req = { status: 'awaiting_approval', estimate: { clipsUsd: 8.6, droneUsd: 1 },
    stages: [{ key: 'clips', state: 'blocked', detail: 'needs approval of $7.40; going on without clips' }, { key: 'drone', state: 'pending' }] };
  const [clips, drone] = pendingApprovals(req);
  assert.equal(clips.usd, 7.4, 'what the stage asks, not the estimate');
  assert.equal(clips.source, 'pc');
  assert.equal(clips.mismatch, true, 'and the screen says the estimate differs');
  assert.equal(clips.ready, true);
  // Only a rough estimate (estimate.rough, tourd's first guess) is called that.
  assert.equal(mismatchLine({ ...clips, estimateRough: true }), 'The PC now asks for $7.40 and Approve covers exactly that; the $8.60 in the estimate above is the rough early estimate.');
  assert.equal(pendingApprovals({ ...req, estimate: { ...req.estimate, rough: true } })[0].estimateRough, true);
  // Not rough: the contract's difference (the estimate counts what is still to go, the approval is the total).
  assert.equal(mismatchLine(clips), 'Approve covers the total the PC asks for, $7.40 (what is already done included); the estimate above shows $8.60 still to go.');
  assert.ok(estimateLines({ rough: true, clips: 1, clipsUsd: 1 })[0].value.includes('rough early estimate'));
  assert.equal(drone.usd, 1, 'no ask from the stage yet: the estimate');
  assert.equal(drone.ready, true, 'awaiting approval: offered');
  // A field from the PC wins over the detail's figure.
  assert.equal(pendingApprovals({ ...req, stages: [{ key: 'clips', state: 'blocked', needUsd: 6.1, detail: 'needs approval of $7.40' }] })[0].usd, 6.1);
  assert.equal(detailUsd('needs your approval of $4.20'), 4.2);
  assert.equal(detailUsd('148 clips running'), null);
});

test('approvals: offered only when the PC asks; at the press the amount must still be the one shown', () => {
  const early = { status: 'rendering', estimate: { clipsUsd: 8.6 }, stages: [{ key: 'clips', state: 'pending' }] };
  assert.equal(pendingApprovals(early)[0].ready, false, 'the rough early estimate is shown, not approvable');
  assert.deepEqual(approvalAtPress(early, 'clips', 8.6), { ok: false, reason: 'not asked for now' });
  const asked = { status: 'awaiting_approval', estimate: { clipsUsd: 8.6 }, stages: [{ key: 'clips', state: 'blocked', detail: 'needs approval of $7.40' }] };
  assert.deepEqual(approvalAtPress(asked, 'clips', 7.4), { ok: true, usd: 7.4 });
  assert.deepEqual(approvalAtPress(asked, 'clips', 8.6), { ok: false, reason: 'changed', usd: 7.4 }, 'a button drawn from an older snapshot writes nothing');
  assert.equal(Req.approve('clips', approvalAtPress(asked, 'clips', 7.4).usd)['approvals.clipsUsd'], 7.4);
});
