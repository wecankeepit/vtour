// The Library and New tour screens (docs/VTOUR-GENERATE.md). Every string that comes from Firestore
// or the PC is put on the page as text (textContent), never as HTML; links only ever get http(s) URLs.

import { getStore, libraryList } from './store.js';
import * as Req from './request.js';
import {
  phase, ordered, initialTicks, summaryLine, estimateLines, fmtKm, STAGE_ICON, fmtUsd, approvalAtPress, mismatchLine, progressStages, isInsetNote,
  gradeBadge, sourceTextShown, rankerLine, templateWhy,
} from './state.js';
import { createSuggester } from './photon.js';
import { titleNode, titleLine, getLang, setLang, langOptions } from '../lang.js';
import { candidateReach, routeBuiltLines } from './reach.js';
import { chosenLine } from './review.js';
import { accelerateOf, chosenAccelerate, goLabel, chosenNote } from './accelerate.js';
import { isAreaFirst, seedCase, seedPlan, initialSelection, chooseAlternative, addStop, removeStop, isCustom, customChoice, countLine, seedReviewPatch, estimatesPlain, CUSTOM } from './seedstep.js';
import { totalsOf } from '../seed/model.js';
import { planOf, goPatch, removeStopPatch, hoursText, approvedUpFront, holdOf, releasePatch, exceededOf, notesLine, reviewMapData } from './plan.js';

const $ = (id) => document.getElementById(id);
const LAST_KEY = 'vtour.lastRequest';
const FORM_KEY = 'vtour.newtour.form';

/** An element with text (never HTML) and attributes. */
export function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'text') e.textContent = String(v);
    else if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of kids) if (c != null) e.append(c);
  return e;
}
/** Only http(s) links from the PC's data. */
export const safeUrl = (u) => {
  try {
    const x = new URL(String(u));
    return x.protocol === 'https:' || x.protocol === 'http:' ? x.href : null;
  } catch {
    return null;
  }
};

let store = null;
let runner = null;
const runnerSubs = new Set();
async function ensureStore() {
  if (store) return store;
  store = await getStore();
  store.watchRunner((r) => {
    runner = r;
    for (const f of runnerSubs) f();
  });
  setInterval(() => { for (const f of runnerSubs) f(); }, 5000); // the pill ages
  return store;
}
function pill(node) {
  const draw = () => {
    const p = phase(null, runner).pc;
    node.textContent = p.label;
    node.classList.toggle('on', p.online);
  };
  runnerSubs.add(draw);
  draw();
}

// --- Library -----------------------------------------------------------------------------------

let libStarted = false;
export async function showLibrary() {
  const st = await ensureStore();
  if (libStarted) return;
  libStarted = true;
  pill($('lib-pc'));
  const thumbs = new Map();
  st.watchTours((docs) => {
    const grid = $('lib-grid');
    grid.replaceChildren();
    const list = libraryList(docs);
    for (const t of list) {
      const img = el('div', { class: 'thumb' });
      if (t.thumb) {
        const p = thumbs.get(t.thumb) || st.thumbUrl(t.thumb).catch(() => null);
        thumbs.set(t.thumb, p);
        p.then((u) => showThumb(img, u, { alt: titleLine(t, t.slug) }));
      }
      const badges = el('div', { class: 'badges' },
        t.hasClips !== false ? el('span', { class: 'badge', text: 'clips' }) : null,
        t.hasDrone !== false ? el('span', { class: 'badge', text: 'drone' }) : null,
        t.hasClips === false && t.hasDrone === false ? el('span', { class: 'badge dim', text: 'panoramas only' }) : null,
        t.layout === 'drone-led' ? el('span', { class: 'badge', text: 'drone-led' }) : null,
        t.test ? el('span', { class: 'badge test', text: 'test' }) : null);
      const meta = [t.lengthM ? fmtKm(+t.lengthM) : null, t.stops != null ? `${+t.stops} stop${+t.stops === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ');
      const card = el('button', { type: 'button', class: 'tcard', 'data-slug': t.slug, onclick: () => openTour(t.slug) },
        img, el('div', { class: 'tbody' }, el('div', { class: 'ttitle' }, titleNode(t, { fallback: t.slug, wrap: true })), el('div', { class: 'tmeta', text: meta }), badges,
          notesLine(t) ? el('div', { class: 'tnotes', text: notesLine(t) }) : null));
      grid.append(card);
    }
    $('lib-msg').textContent = list.length ? '' : 'No tours yet.';
  });
}

/**
 * Put a tour's thumbnail into its card once the image has loaded (a thumb not uploaded yet keeps the
 * card's gradient). The URL is used exactly as given: a Storage download URL is already percent-
 * encoded (tours%2F...), and re-encoding it (encodeURI, for a CSS url()) asked for tours%252F... and
 * got a 403, which left every hosted card blank. Returns the <img>.
 */
export function showThumb(box, url, { alt = '', Img = globalThis.Image } = {}) {
  if (!url || !box || !Img) return null;
  const im = new Img();
  im.alt = alt;
  im.decoding = 'async';
  im.onload = () => {
    box.replaceChildren?.(im);
    box.classList?.add('loaded');
  };
  im.src = url;
  return im;
}

export function openTour(slug) {
  const q = new URLSearchParams({ tour: slug });
  const cur = new URLSearchParams(location.search);
  for (const k of ['mockRunner', 'remote']) if (cur.has(k)) q.set(k, cur.get(k)); // dev flags carry over
  location.href = `${location.pathname}?${q}`;
}

// --- New tour ----------------------------------------------------------------------------------

const form = { from: { text: '' }, to: { text: '' }, mode: 'walk', prompt: '', stopCount: Req.STOPS_DEFAULT };
let reqId = null;
let req = null;
let unwatch = null;
let ticks = new Set();
let ticksFor = null; // the candidates the ticks belong to (a new list resets them)
// Area-first seeding (request.seed, src/gen/seedstep.js): the case, the plan, the selection (an alternative's
// stops in order, then hand changes), the map of route choices, and what they were made from.
const seed = { c: null, plan: null, sel: null, key: null, map: null, mapP: null, fitFor: null };
if (import.meta.env?.DEV) window.__seedstep = seed; // checks only (scripts/seedstep-check.mjs)
const seedKey = (d) => JSON.stringify([candKey(d), (d?.alternatives || []).map((a) => [a?.key, (a?.stops || []).join(',')]), d?.defaultKey ?? null]);
// Whether the person went back to the stops from the review (a view only: nothing is written until Review
// tour again). The plan's own state (planReq, planClips) is with renderReview.
let backToStops = false;
let reviewTimer = null;
let map = null;
let ntStarted = false;
let busy = false;
let errMsg = ''; // the last action's failure, shown until the next action
// The stop ranker chosen for the next Suggest / Ask again: 'grades' (a few cents; the default) or
// 'standard' (free). Never saved: Graded every time the screen opens; a Standard choice is kept only
// across the Suggest that sent it.
const RANKER_DEFAULT = 'grades';
let ranker = RANKER_DEFAULT;
let keepRanker = false;
const memo = new Map();
/** Whether `key` differs from the last one drawn under `name` (lists are rebuilt only on a change, so a
 * tap is never lost to a redraw). */
const fresh = (name, key) => {
  if (memo.get(name) === key) return false;
  memo.set(name, key);
  return true;
};

function saveForm() {
  try { sessionStorage.setItem(FORM_KEY, JSON.stringify(form)); } catch { /* private */ }
}
function loadForm() {
  try { Object.assign(form, JSON.parse(sessionStorage.getItem(FORM_KEY) || '{}')); } catch { /* none */ }
}

/** opened: the screen comes from another screen (or the app's start), not from itself. */
export async function showNewTour(id, { opened = true } = {}) {
  await ensureStore();
  if (!ntStarted) {
    ntStarted = true;
    loadForm();
    wireForm();
    pill($('nt-pc'));
    runnerSubs.add(render);
    loadMap();
    window.addEventListener('keydown', (e) => {
      if ($('newtour').hidden || $('nt-seed').hidden || e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.('input, textarea, select, [contenteditable]')) return;
      const n = +e.key;
      const ch = n >= 1 && n <= 9 ? seed.c?.choices[n - 1] : null;
      const ph = phase(req, runner);
      if (!ch || !seedCanChoose(ph) || busy) return;
      e.preventDefault();
      seedChoose(ch.key);
    });
  }
  const want = id || null;
  // Graded every time the screen opens (or another request is opened), except right after this
  // screen's own Suggest.
  if (!keepRanker && (want !== reqId || opened)) ranker = RANKER_DEFAULT;
  keepRanker = false;
  $('nt-ranker').value = ranker;
  if (want !== reqId) watch(want);
  render();
}

function watch(id) {
  unwatch?.();
  unwatch = null;
  reqId = id;
  req = null;
  planReq = null;
  planClips = false;
  accelKey = null;
  removedIds = new Set();
  backToStops = false;
  seed.c = null;
  seed.key = null;
  if (!id) return;
  try { localStorage.setItem(LAST_KEY, id); } catch { /* private */ }
  let synced = null; // the status the form was last filled from
  unwatch = store.watchRequest(id, (d) => {
    req = d;
    if (d && ticksFor !== candKey(d)) {
      ticks = initialTicks(d);
      ticksFor = candKey(d);
    }
    if (d && isAreaFirst(d)) {
      if (seed.key !== seedKey(d)) {
        seed.c = seedCase(d);
        seed.plan = seedPlan(d.seed);
        seed.sel = initialSelection(d, seed.c);
        seed.key = seedKey(d);
      }
    } else seed.c = null;
    if (d && d.status !== synced) {
      // The form shows what was asked: on the first snapshot and when the status moves on, not on
      // every write (an edit for "Ask again" is not undone by the PC's progress).
      for (const k of ['from', 'to']) if (d[k]) form[k] = { ...d[k] };
      if (d.mode) form.mode = d.mode;
      if (typeof d.prompt === 'string') form.prompt = d.prompt;
      if (d.stopCount != null) form.stopCount = d.stopCount;
      synced = d.status;
      fillForm();
    }
    render();
  });
}
// The pins: the ends as picked, else where the PC found the typed ones.
const pinOf = (end) => (form[end]?.lat != null ? form[end] : req?.[`${end}Resolved`]?.lat != null ? req[`${end}Resolved`] : form[end]);
const fitEnds = () => {
  memo.set('pins', JSON.stringify([pinOf('from'), pinOf('to')]));
  map?.setEnds(pinOf('from'), pinOf('to'), true);
};
const candKey = (d) => JSON.stringify((d?.candidates || []).map((c) => [c.id, c.selected])); // a new list resets the ticks

function fillForm() {
  if (document.activeElement !== $('nt-from')) $('nt-from').value = form.from.text || '';
  if (document.activeElement !== $('nt-to')) $('nt-to').value = form.to.text || '';
  if (document.activeElement !== $('nt-prompt')) $('nt-prompt').value = form.prompt || '';
  $('nt-stops').value = String(form.stopCount);
  for (const b of document.querySelectorAll('#newtour .seg button')) b.setAttribute('aria-pressed', String(b.dataset.mode === form.mode));
  $('nt-count').textContent = `${($('nt-prompt').value || '').length} / ${Req.PROMPT_MAX}`;
}

function wireForm() {
  const bias = () => map?.center() || null;
  for (const end of ['from', 'to']) {
    const input = $(`nt-${end}`);
    const list = $(`nt-${end}-sugg`);
    let items = [];
    let active = -1;
    const close = () => {
      list.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      active = -1;
    };
    const choose = (pl) => {
      form[end] = { text: pl.text, lat: pl.lat, lon: pl.lon };
      input.value = pl.text;
      close();
      saveForm();
      fitEnds();
    };
    const sug = createSuggester({
      bias,
      onResults: (text, places) => {
        if (input.value.trim() !== text) return;
        items = places;
        list.replaceChildren(...places.map((pl, i) => el('li', { role: 'option', id: `nt-${end}-o${i}`, 'aria-selected': 'false',
          onpointerdown: (e) => { e.preventDefault(); choose(pl); } }, el('span', { class: 'sname', text: pl.name }), el('span', { class: 'sdetail', text: pl.detail }))));
        list.hidden = places.length === 0 || document.activeElement !== input;
        input.setAttribute('aria-expanded', String(!list.hidden));
      },
    });
    input.addEventListener('input', () => {
      form[end] = { text: input.value }; // typed: plain text until a suggestion is chosen (the PC geocodes it)
      saveForm();
      sug.input(input.value);
    });
    input.addEventListener('keydown', (e) => {
      if (list.hidden || !items.length) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        [...list.children].forEach((li, i) => li.setAttribute('aria-selected', String(i === active)));
        input.setAttribute('aria-activedescendant', `nt-${end}-o${active}`);
      } else if (e.key === 'Enter' && active >= 0) {
        e.preventDefault();
        choose(items[active]);
      } else if (e.key === 'Escape') close();
    });
    input.addEventListener('blur', () => setTimeout(close, 150));
  }
  $('nt-swap').onclick = () => {
    [form.from, form.to] = [form.to, form.from];
    saveForm();
    fillForm();
    fitEnds();
  };
  for (const b of document.querySelectorAll('#newtour .pick')) {
    b.onclick = () => {
      const end = b.dataset.pick;
      if (!map) return;
      b.classList.add('on');
      map.pick(end, (pl) => {
        b.classList.remove('on');
        if (!pl) return;
        form[end] = pl;
        saveForm();
        fillForm();
        fitEnds();
      });
    };
  }
  for (const b of document.querySelectorAll('#newtour .seg button')) {
    b.onclick = () => {
      form.mode = b.dataset.mode;
      saveForm();
      fillForm();
    };
  }
  const setStops = (n) => {
    form.stopCount = Math.max(0, Math.min(Req.STOPS_MAX, Math.round(+n || 0)));
    saveForm();
    fillForm();
  };
  $('nt-stops-dec').onclick = () => setStops(form.stopCount - 1);
  $('nt-stops-inc').onclick = () => setStops(form.stopCount + 1);
  $('nt-stops').addEventListener('change', () => setStops($('nt-stops').value));
  $('nt-prompt').addEventListener('input', () => {
    form.prompt = $('nt-prompt').value.slice(0, Req.PROMPT_MAX);
    $('nt-count').textContent = `${form.prompt.length} / ${Req.PROMPT_MAX}`;
    saveForm();
  });
  // The viewer's language (per browser): titles come back in it; sent with each request.
  const langSel = $('nt-lang');
  const fillLang = () => {
    const cur = getLang();
    langSel.replaceChildren(...langOptions(cur).map((o) => el('option', { value: o.code, text: o.label })));
    langSel.value = cur;
  };
  fillLang();
  langSel.addEventListener('change', () => {
    setLang(langSel.value);
    fillLang();
  });
  $('nt-ranker').addEventListener('change', () => {
    ranker = $('nt-ranker').value === 'standard' ? 'standard' : 'grades';
  });
  $('nt-suggest').onclick = () => act(async () => {
    const doc = Req.newRequest({ ...form, ranker, lang: getLang() });
    const id = await store.createRequest(doc);
    keepRanker = true;
    location.hash = `#new/${id}`;
  });
  $('nt-again').onclick = () => act(async () => {
    const patch = Req.askAgain({ ...form, ranker, lang: getLang(), from: changed('from') ? form.from : null, to: changed('to') ? form.to : null });
    await store.updateRequest(reqId, patch);
  });
  // Review tour: the stops go to the PC for cost and time; nothing runs until Start tour.
  $('nt-go').onclick = () => act(async () => {
    // Area-first: the chosen stops in their own order and which route (or "custom"); else the ticks by route.
    await store.updateRequest(reqId, seed.c && isAreaFirst(req) ? seedReviewPatch(seed.c, seed.sel) : Req.reviewTour(req.candidates, ticks));
    backToStops = false;
  });
  $('nt-back').onclick = () => {
    backToStops = true;
    render();
  };
  // The one Go: everything approved up front (src/gen/plan.js), from the plan shown.
  $('nt-start').onclick = () => act(() => store.updateRequest(reqId, goPatch(planOf(req, { clips: planClips }), { removedStopIds: removedNow(), accelerate: chosenAccelerate(accelerateOf(req.review), accelKey) })));
  // A hold: a new Go with a new approval releases it.
  $('nt-release').onclick = () => act(() => store.updateRequest(reqId, releasePatch(holdOf(req))));
  // An older runner never answers review: start as before the review step.
  $('nt-nogo').onclick = () => act(() => store.updateRequest(reqId, Req.go(req.candidates, ticks, undefined, req.mode)));
  $('nt-cancel').onclick = () => act(() => store.updateRequest(reqId, Req.cancel()));
  $('nt-open').onclick = () => req?.result?.slug && openTour(req.result.slug);
  // Resume a cancelled request: the PC keeps what is done and brings it back to the review.
  $('nt-resume').onclick = () => act(() => store.updateRequest(reqId, Req.resume()));
  $('nt-new').onclick = () => {
    location.hash = '#new';
  };
  $('nt-reset').onclick = () => {
    location.hash = '#new';
  };
}
const changed = (end) => req && JSON.stringify(req[end] || {}) !== JSON.stringify(Req.place(form[end], end));

async function act(fn) {
  if (busy) return;
  busy = true;
  errMsg = '';
  try {
    await fn();
  } catch (e) {
    errMsg = e instanceof Req.RequestError ? e.message : `Could not send: ${e?.code || e?.message || e}`;
  } finally {
    busy = false;
    render();
  }
}

function render() {
  if (!ntStarted) return;
  const ph = phase(req, runner);
  const offline = !ph.pc.online;
  const formLocked = ['working', 'done'].includes(ph.phase);
  for (const id of ['nt-from', 'nt-to', 'nt-prompt', 'nt-stops', 'nt-swap', 'nt-stops-dec', 'nt-stops-inc', 'nt-ranker', 'nt-lang']) $(id).disabled = formLocked;
  for (const b of document.querySelectorAll('#newtour .seg button, #newtour .pick')) b.disabled = formLocked;
  // Sending needs the PC on.
  const sug = $('nt-suggest');
  sug.hidden = !['form'].includes(ph.phase) && !!reqId;
  sug.disabled = offline || busy;
  sug.textContent = offline ? 'Suggest stops (the PC must be on)' : 'Suggest stops';
  $('nt-reset').hidden = !reqId;
  $('nt-note').textContent = errMsg || (ph.phase === 'reviewing' ? '' : ph.note) || (reqId && !req ? 'Loading the request…' : '');
  // The runner's own progress line while it finds stops (worker3's progress.note).
  $('nt-prog').hidden = !(ph.phase === 'waiting' && ph.progress);
  $('nt-prog').textContent = ph.phase === 'waiting' ? ph.progress || '' : '';
  $('nt-note').classList.toggle('err', !!errMsg);
  // Candidates.
  const reviewing = ['review', 'reviewing'].includes(ph.phase);
  if (!reviewing) backToStops = false;
  const showC = ph.phase === 'candidates' || (ph.phase === 'waiting' && req?.candidates?.length) || (reviewing && backToStops);
  $('nt-cands').hidden = !showC;
  // Area-first (request.seed): the route choices and the plan; else the corridor list as before.
  const seeded = showC && !!seed.c && isAreaFirst(req);
  $('nt-seed').hidden = !seeded;
  $('nt-seedmap').hidden = !seeded;
  for (const id of ['nt-summary', 'nt-list', 'nt-rinfo']) $(id).hidden = seeded;
  if (seeded) {
    if (fresh('seed', JSON.stringify([seed.key, seed.sel, ph.phase, offline, busy, backToStops, req.stopCount, req.candidatesNote]))) renderSeedStep(ph, offline);
  } else if (showC && fresh('cands', JSON.stringify([req.candidates, [...ticks], ph.phase, offline, busy, req.candidatesNote, req.rankerInfo || null, backToStops]))) renderCandidates(ph, offline);
  // Before you start.
  const showR = reviewing && !backToStops;
  $('nt-review').hidden = !showR;
  if (showR) renderReview(ph, offline);
  // An older runner may never answer: look again when the wait for a review runs out.
  clearTimeout(reviewTimer);
  if (ph.phase === 'reviewing' && !ph.noReview) reviewTimer = setTimeout(render, 5000);
  if (map && fresh('pins', JSON.stringify([pinOf('from'), pinOf('to')]))) map.setEnds(pinOf('from'), pinOf('to'));
  const mapCands = req?.status !== 'candidates_requested' ? ordered(req?.candidates) : [];
  const md = reviewMapData(req, showC, ticks, mapCands);
  const ml = md.line;
  const mKey = [ml?.length, ml?.[0], ml?.[Math.floor((ml?.length || 0) / 2)], ml?.at?.(-1), md.cands.map((c) => [c.id, c.lat, c.lon]), [...md.ticks]];
  if (map && fresh('map', JSON.stringify(mKey))) {
    map.setRoute(ml, md.cands, md.ticks);
  }
  // Working.
  const working = ['working', 'done', 'error', 'cancelled'].includes(ph.phase);
  // After a resume the request is back at the review (or the stops) with stages already done: their
  // Progress list stays on show, green.
  const doneBefore = !working && (req?.stages || []).some((s) => s.state === 'done');
  const showW = working || doneBefore;
  $('nt-work').hidden = !showW;
  if (showW && fresh('work', JSON.stringify([req.estimate, req.options || null, req.stages, req.approvals, req.skipStages, req.result, req.error, req.approval || null, req.held || null, req.notes || null, ph.phase, ph.canCancel, busy, offline]))) renderWork(ph, { progressOnly: !working, offline });
}

function renderCandidates(ph, offline) {
  const list = $('nt-list');
  const cands = ordered(req.candidates);
  list.replaceChildren(...cands.map((c, i) => {
    const box = el('input', { type: 'checkbox', id: `nt-c-${i}`, 'aria-label': `Include ${titleLine(c, 'this stop')}` });
    box.checked = ticks.has(c.id);
    box.disabled = ph.phase !== 'candidates';
    box.onchange = () => {
      if (box.checked) ticks.add(c.id);
      else ticks.delete(c.id);
      render();
    };
    const link = safeUrl(c.sourceUrl);
    const badge = gradeBadge(c.grades);
    const head = el('div', { class: 'chead' },
      el('span', { class: 'cnum', text: String(i + 1) }),
      el('label', { for: `nt-c-${i}`, class: 'ctitle' }, titleNode(c, { fallback: '(untitled)', wrap: true })),
      badge ? el('span', { class: `cgrade ${badge.tone}`, text: badge.text, title: badge.title }) : null,
      c.kind ? el('span', { class: 'ckind', text: c.kind }) : null);
    const srcText = sourceTextShown(c);
    // How the route reaches it: the PC's honest line ("a 140 m walk from the road, included"), and what a
    // large detour adds; before the route is built, the distance off it, as before.
    const reach = candidateReach(c);
    return el('li', { class: `cand${box.checked ? ' on' : ''}`, 'data-id': c.id },
      box,
      el('div', { class: 'cbody' }, head,
        c.blurb ? el('p', { class: 'cblurb', text: c.blurb }) : null,
        c.why ? el('p', { class: templateWhy(c) ? 'cwhy tmpl' : 'cwhy', text: c.why }) : null,
        srcText ? el('details', { class: 'csrc' }, el('summary', { text: 'source text' }), el('p', { text: srcText })) : null,
        el('p', { class: 'cmeta' }, el('span', { class: reach.warn ? 'creach warn' : 'creach', text: reach.where }),
          reach.adds ? el('span', { class: 'cadds', text: reach.adds }) : null,
          link ? el('a', { href: link, target: '_blank', rel: 'noopener noreferrer', text: c.source ? `${c.source} ↗` : 'source ↗' }) : null)));
  }));
  $('nt-summary').textContent = summaryLine(req, ticks);
  $('nt-cnote').textContent = req.candidatesNote || '';
  $('nt-rinfo').textContent = rankerLine(req.rankerInfo);
  const go = $('nt-go');
  const canChoose = ph.phase === 'candidates' || (['review', 'reviewing'].includes(ph.phase) && backToStops);
  const n = [...ticks].filter((id) => cands.some((c) => c.id === id)).length;
  go.disabled = offline || busy || !canChoose;
  go.textContent = offline ? 'Review tour (the PC must be on)' : `Review tour (${n} stop${n === 1 ? '' : 's'})`;
  const again = $('nt-again');
  again.disabled = offline || busy || !canChoose;
  again.textContent = offline ? 'Ask again (the PC must be on)' : 'Ask again';
}

// --- The area-first stop step (src/gen/seedstep.js) ------------------------------------------------

const seedCanChoose = (ph) => ph.phase === 'candidates' || (['review', 'reviewing'].includes(ph.phase) && backToStops);

function setSeedSel(sel) {
  seed.sel = sel;
  render();
}

/** Pick a route choice: its stops in its order replace the selection. */
function seedChoose(key) {
  if (!seed.c || !seed.c.choices.some((x) => x.key === key)) return;
  setSeedSel(chooseAlternative(seed.c, key));
}

function seedMapNow() {
  if (!seed.mapP) {
    seed.mapP = import('../seed/routeMap.js').then(({ createRouteChoiceMap }) => createRouteChoiceMap($('nt-seedmap'))).then((m) => {
      seed.map = m;
      return m;
    }).catch((e) => {
      $('nt-map-msg').hidden = false;
      $('nt-map-msg').textContent = `The route map could not load (${e?.message || e}); the lists still work.`;
      return null;
    });
  }
  return seed.mapP;
}

function renderSeedStep(ph, offline) {
  const c = seed.c;
  const sel = seed.sel;
  const plan = seed.plan;
  const can = seedCanChoose(ph) && !busy;
  const custom = isCustom(c, sel);
  const base = c.choices.find((x) => x.key === sel.key);
  // The plan: what the prompt was read as, each criterion with what judged it, anything not judged in red.
  $('nt-sd-plan').replaceChildren(...[
    el('div', { class: 'sd-read' }, el('b', { text: 'Read as: ' }), plan.readAs || (plan.prompt ? plan.prompt : 'no prompt: notable places of many kinds')),
    plan.criteria.length ? el('ul', { class: 'sd-crit' }, ...plan.criteria.map((k) => el('li', { class: k.state === 'judged' ? null : k.state, 'data-state': k.state },
      el('span', { class: 'sd-crit-t', text: k.text }),
      el('span', { class: 'sd-crit-by', text: k.line })))) : null,
    ...plan.filters.map((f) => el('div', { class: 'sd-line' }, el('b', { text: 'Filter: ' }), `${f.asks}${f.as ? ` → ${f.as}` : ''}`)),
    plan.position ? el('div', { class: 'sd-line' }, el('b', { text: 'Placed: ' }), `${plan.position.text}${plan.position.why ? ` (${plan.position.why})` : ''}`) : null,
    plan.planWarning ? el('p', { class: 'sd-warn', role: 'note', text: plan.planWarning }) : null,
    // Every stage skipped or cut short (a lookup off, capped, held or failed; grading capped; the chooser failed).
    plan.stageWarnings.length ? el('div', { class: 'sd-stages', role: 'note' }, el('b', { text: 'Skipped or cut short:' }),
      el('ul', {}, ...plan.stageWarnings.map((w) => el('li', { text: w })))) : null,
    plan.costs ? el('div', { class: 'sd-line dim', text: plan.costs }) : null,
  ].filter(Boolean));
  // The stop count: the requester's target, and what the prompt implies when it says its own.
  const cl = countLine(req, plan, sel);
  $('nt-sd-count').replaceChildren(...[el('span', { text: cl.differs ? `${cl.base}.` : cl.text }),
    cl.differs ? el('span', { class: 'sd-implied', text: ` The prompt asks for ${cl.implied.n} stop${cl.implied.n === 1 ? '' : 's'} (${cl.implied.why || 'its own count'}): the routes below are planned for that. Change the stop count above and ask again for a different number.` }) : null].filter(Boolean));
  // The route choices, each with its stops, drive time against direct, the estimates and its note, in plain text.
  $('nt-sd-alts').replaceChildren(...c.choices.map((ch, i) => {
    const t = totalsOf(ch, c);
    const on = ch.key === sel.key;
    return el('button', { type: 'button', class: `sd-alt${on ? ' on' : ''}${on && custom ? ' changed' : ''}`, 'data-key': ch.key, 'aria-pressed': String(on && !custom),
      disabled: can ? null : '', title: `${ch.label} (${i + 1})`, onclick: () => seedChoose(ch.key) },
    el('span', { class: 'sd-alt-h' }, el('span', { class: 'sl-sw', style: `background:${ch.color}` }), ch.label,
      ch.key === c.defaultKey ? el('span', { class: 'sd-tag', text: 'suggested' }) : null, on && custom ? el('span', { class: 'sd-tag warn', text: 'changed by hand' }) : null),
    // The note first (a stretched route says so: "7 stops need 1.53x; shown at that"), then the rule.
    ch.note ? el('span', { class: 'sd-alt-note', text: ch.note }) : null,
    ch.sameAs ? el('span', { class: 'sd-alt-l', text: `The same route as ${ch.sameLabel}.` }) : null,
    ch.rule ? el('span', { class: 'sd-alt-l dim', text: ch.rule }) : null,
    el('span', { class: 'sd-alt-l', text: [`${ch.stops.length} stop${ch.stops.length === 1 ? '' : 's'}`, t.time ? `${t.time} drive` : '', t.vsTime ? `${t.vsTime}` : '', t.length].filter(Boolean).join(' · ') }),
    estimatesPlain(ch.estimates) ? el('span', { class: 'sd-alt-l', text: estimatesPlain(ch.estimates) }) : null);
  }));
  // A hand change: said plainly; the review works the route out again for these stops.
  $('nt-sd-custom').hidden = !custom;
  $('nt-sd-custom').textContent = custom ? `Custom: you changed the stops${base ? ` of ${base.label}` : ''}. They are now in order along the direct route; the review works out the route for them.` : '';
  const byId = c.byId;
  $('nt-sd-chosen').replaceChildren(...sel.ids.map((id, i) => {
    const p = byId.get(id);
    return el('li', { 'data-id': id },
      el('span', { class: 'sd-n', text: String(i + 1) }),
      el('span', { class: 'sd-ct' }, p?.name || id, p?.grade ? el('span', { class: 'cgrade', text: p.grade }) : null),
      el('span', { class: 'sd-btns' },
        el('button', { type: 'button', class: 'sd-b', text: '×', 'aria-label': `Remove ${p?.name || id}`, disabled: can ? null : '', onclick: () => setSeedSel(removeStop(c, sel, id)) })));
  }));
  if (!sel.ids.length) $('nt-sd-chosen').append(el('li', { class: 'note', text: 'No stops: the tour rides from A to B.' }));
  // Every candidate: grade, the why, judged on / not judged on, evidence; a tick adds or removes it by hand.
  const chosen = new Set(sel.ids);
  const cands = c.list;
  $('nt-sd-list').replaceChildren(...cands.map((x, i) => {
    const box = el('input', { type: 'checkbox', id: `nt-sd-c-${i}`, 'aria-label': `Include ${x.title}` });
    box.checked = chosen.has(x.id);
    box.disabled = !can;
    box.onchange = () => setSeedSel(box.checked ? addStop(c, sel, x.id) : removeStop(c, sel, x.id));
    return el('li', { class: `cand${box.checked ? ' on' : ''}`, 'data-id': x.id }, box,
      el('div', { class: 'cbody' },
        el('div', { class: 'chead' }, el('label', { for: `nt-sd-c-${i}`, class: 'ctitle', text: x.title }),
          x.grade ? el('span', { class: 'cgrade', text: x.grade, title: x.cappedAt ? `grade, capped at ${x.cappedAt}` : 'grade' }) : null, x.kind ? el('span', { class: 'ckind', text: x.kind }) : null),
        x.why ? el('p', { class: 'cwhy', text: x.why }) : null,
        x.cappedAt ? el('p', { class: 'sd-judged', text: `grade capped at ${x.cappedAt} for want of evidence` }) : null,
        x.parallel ? el('p', { class: 'sd-judged', text: `Parallel Places: ${x.parallel}` }) : null,
        x.citedBy.length ? el('p', { class: 'sd-judged', text: `cited by ${x.citedBy.join(', ')}` }) : null,
        x.judgedOn.length || x.notJudgedOn.length ? el('p', { class: 'sd-judged' },
          x.judgedOn.length ? el('span', { text: `judged on ${x.judgedOn.join(', ')}` }) : null,
          x.notJudgedOn.length ? el('span', { class: 'sd-not', text: `not judged on ${x.notJudgedOn.join(', ')}` }) : null) : null,
        x.evidence.length ? el('p', { class: 'cmeta' }, ...x.evidence.map((e) => el('a', { href: e.url, target: '_blank', rel: 'noopener noreferrer', text: `${e.label} ↗` }))) : null));
  }));
  // Ask again / Review tour.
  const go = $('nt-go');
  go.disabled = offline || busy || !seedCanChoose(ph);
  const n = sel.ids.length;
  go.textContent = offline ? 'Review tour (the PC must be on)' : `Review tour (${n} stop${n === 1 ? '' : 's'}${custom ? ', custom' : ''})`;
  const again = $('nt-again');
  again.disabled = offline || busy || !seedCanChoose(ph);
  again.textContent = offline ? 'Ask again (the PC must be on)' : 'Ask again';
  $('nt-cnote').textContent = req.candidatesNote || '';
  // The map: the area, every candidate, the routes; the shown one is the chosen route (or the stops by hand).
  seedMapNow().then((m) => {
    if (!m || seed.c !== c) return;
    const fit = seed.fitFor !== seed.key;
    seed.fitFor = seed.key;
    m.setCase(c, { fit });
    m.setChoices(custom ? [...c.choices, customChoice(c, seed.sel)] : c.choices);
    m.show(custom ? CUSTOM : seed.sel.key, { faint: true });
    if (fit) m.map.resize();
  });
}

/** Whether the request needs its drone film (drone-led: the runner's droneRequired, or Stops only chosen). */
const droneRequired = (r) => r?.droneRequired === true || r?.options?.streetview === 'stops';

// --- Before you start: the plan, and the one Go (src/gen/plan.js) ---------------------------------

// The request the plan last showed (kept while the runner re-plans after a stop is removed: shown dimmed).
let planReq = null;
let planClips = false; // the clips opt-in (unticked until the person ticks it, before Go)
let accelKey = null; // the rented-computer choice for the film (an option's key; null: this PC, the default)
let removedIds = new Set(); // the stops removed on the review (sent with the Go)
const removedNow = () => {
  const sel = new Set((req?.selectedStopIds || []).map(String));
  return [...removedIds].filter((id) => !sel.has(id));
};

function renderReview(ph, offline) {
  const fresh = ph.phase === 'review' && req.review ? req : null;
  if (fresh) planReq = fresh;
  // After a stop is removed the runner works the plan out again: the last one stays, dimmed, "updating".
  const updating = ph.phase === 'reviewing' && !!planReq;
  const src = fresh || (updating ? { ...planReq, selectedStopIds: req.selectedStopIds } : null);
  const waiting = !src;
  $('nt-rv-wait').hidden = !waiting && !updating;
  $('nt-rv-wait').textContent = updating ? 'Updating the route and costs…'
    : waiting ? (ph.noReview ? 'No answer from the PC about cost and time: it may be an older version. You can start without a review, as before.' : ph.note || 'The PC is working out the route, the stops and the costs…') : '';
  const prog = waiting && ph.progress && !$('nt-rv-wait').textContent.toLowerCase().includes(ph.progress.toLowerCase()) ? ph.progress : '';
  $('nt-rv-prog').hidden = !prog;
  $('nt-rv-prog').textContent = prog;
  $('nt-rv-body').hidden = waiting;
  $('nt-rv-body').classList.toggle('updating', updating);
  $('nt-nogo').hidden = !(waiting && ph.noReview);
  $('nt-nogo').disabled = offline || busy;
  $('nt-back').disabled = busy;
  const start = $('nt-start');
  if (waiting) {
    start.disabled = true;
    start.textContent = 'Go';
    return;
  }
  const plan = planOf(src, { clips: planClips });
  // Back here after Go: the stops changed and the new total is over what was approved. Ask again.
  const over = fresh ? exceededOf(req) : null;
  $('nt-pl-exceeded').hidden = !over;
  $('nt-pl-exceeded').textContent = over ? `The new plan costs ${fmtUsd(over.newUsd)}, more than the ${fmtUsd(over.approvedUsd)} you approved. Nothing more was spent: approve the new total to go on.` : '';
  $('nt-rv-rough').hidden = !src.review?.rough;
  // The route as built to reach the stops: its length, what the stops added, and each stop's honest line.
  const rb = routeBuiltLines(src.routeBuilt || src.review?.routeBuilt, src.candidates);
  const box = $('nt-rv-route');
  box.hidden = !rb;
  if (rb) {
    box.replaceChildren(el('p', { class: 'rv-route-sum', text: rb.summary }),
      rb.order ? el('p', { class: 'rv-info', text: rb.order }) : null);
  }
  // The stops, each with a remove button: removing re-routes and re-estimates on the PC (free).
  $('nt-pl-stops').replaceChildren(...plan.stops.map((st) => el('li', { 'data-id': st.id },
    el('div', {}, el('span', { class: 'pl-title' }, titleNode(st, { wrap: true })), st.kind ? el('span', { class: 'pl-kind', text: st.kind }) : null),
    st.why ? el('div', { class: 'pl-why', text: st.why }) : null,
    st.where ? el('div', { class: 'pl-where', text: st.where }) : null,
    el('button', { type: 'button', class: 'pl-x', 'aria-label': `Remove ${st.title}`, title: `Remove ${st.title}`, text: '×', disabled: updating || busy || offline ? '' : null,
      onclick: () => act(async () => {
        ticks.delete(st.id);
        removedIds.add(st.id);
        await store.updateRequest(reqId, removeStopPatch(req, st.id));
      }) }))));
  if (!plan.stops.length) $('nt-pl-stops').append(el('li', { class: 'note', text: 'No stops: the tour rides the route from end to end.' }));
  // The cost, line by line; clips an opt-in, unticked until ticked.
  const cost = $('nt-pl-cost');
  cost.replaceChildren(...plan.lines.flatMap((l) => {
    const val = el('span', { class: `pc-val${l.warn ? ' warn' : ''}` }, l.value, l.note ? el('small', { text: l.note }) : null);
    if (!l.optIn) return [el('span', { class: 'pc-label', text: l.label }), val];
    const box = el('input', { type: 'checkbox', id: 'pl-clips' });
    box.checked = !!l.on;
    box.disabled = updating || busy;
    box.addEventListener('change', () => { planClips = box.checked; render(); });
    return [el('label', { class: 'pc-label', for: 'pl-clips' }, box, l.label), val];
  }));
  // The drone film: this PC (free, the default) or rented computers to finish sooner. Nothing new without the runner's options.
  const acc = accelerateOf(src.review);
  const pick = chosenAccelerate(acc, accelKey);
  if (accelKey && !pick) accelKey = null; // the plan changed and no longer offers it: back to this PC
  $('nt-pl-accel').hidden = !acc;
  $('nt-pl-accel').disabled = updating || busy;
  $('nt-pl-accel-opts').replaceChildren(...(acc ? [{ key: '', line: acc.local.line, note: 'free' }, ...acc.options.map((o) => ({ key: o.key, line: o.line, note: o.detail }))] : [])
    .map((o) => {
      const radio = el('input', { type: 'radio', name: 'pl-accel', value: o.key, id: `pl-accel-${o.key || 'pc'}` });
      radio.checked = (accelKey || '') === o.key;
      radio.addEventListener('change', () => { accelKey = o.key || null; render(); });
      return el('label', { class: 'pl-accel-opt', for: radio.id }, radio, el('span', {}, o.line, el('small', { text: o.note })));
    }));
  $('nt-pl-total').textContent = `Total to approve: ${fmtUsd(plan.approveUsd)}${plan.spentUsd > 0 ? ` (plus ${fmtUsd(plan.spentUsd)} already spent on grading)` : ''}`;
  const h = hoursText(plan.hours);
  $('nt-pl-after').textContent = `After Go the PC builds it on its own${h ? `, ${h}` : ''}; it appears in the library when done. Nothing later asks for approval unless the PC has to hold it (a drone overrun past its stop, or a machine failure).`;
  start.disabled = !plan.ready || updating || offline || busy;
  start.textContent = offline ? 'Go (the PC must be on)' : goLabel(fmtUsd(plan.approveUsd), pick);
}

function renderWork(ph, { progressOnly = false, offline = false } = {}) {
  // Approved in one Go: it builds on its own and appears in the library; only a hold asks again.
  const upFront = approvedUpFront(req) && !progressOnly;
  const info = $('nt-goinfo');
  info.hidden = !upFront || ph.phase === 'done' || req.status === 'held'; // a hold says what it needs instead
  if (upFront) {
    const h = hoursText(planOf(req, { clips: !!req.options?.clips }).hours);
    info.textContent = ph.after
      ? `Approved ${fmtUsd(req.approval.totalUsd)}. It is in your library now; the PC finishes the rest on its own. You can leave this page.`
      : `Approved ${fmtUsd(req.approval.totalUsd)}. The PC builds it on its own; it will appear in the library when done${h ? ` (${h})` : ''}. You can leave this page.`;
    const rented = chosenNote(req);
    if (rented) info.textContent += ` ${rented}`;
  }
  $('nt-flight').hidden = req.status !== 'waiting_for_flight';
  const hold = holdOf(req);
  $('nt-holdbox').hidden = !hold;
  $('nt-hold').textContent = hold ? `On hold: ${hold.message}` : '';
  const rel = $('nt-release');
  rel.hidden = !hold?.approval;
  rel.disabled = busy || offline;
  rel.textContent = hold?.usd != null ? `Go again: approve ${fmtUsd(hold.usd)}` : 'Go again';
  // The street inset's note is its row in the progress list below.
  const notes = notesLine({ notes: (Array.isArray(req.notes) ? req.notes : []).filter((n) => !isInsetNote(n)) });
  $('nt-notes').hidden = !notes;
  $('nt-notes').textContent = notes;
  $('nt-estbox').hidden = progressOnly;
  const dl = $('nt-est');
  const chosen = chosenLine(req.options, req.review);
  const lines = [...(chosen ? [{ label: 'Chosen', value: chosen }] : []), ...estimateLines(req.estimate)];
  dl.replaceChildren(...lines.flatMap((x) => [el('dt', { text: x.label }), el('dd', { class: x.warn ? 'warn' : null, text: x.value })]));
  if (!req.estimate) dl.append(el('dd', { text: ph.phase === 'working' ? 'Waiting for the PC’s estimate…' : '—' }));
  const ap = $('nt-approve');
  ap.replaceChildren(...(ph.approvals || []).map((a) => el('div', { class: 'appr' },
    el('span', { class: 'alabel', text: a.ready ? `${a.label}: ${fmtUsd(a.usd)}` : `${a.label}: ${fmtUsd(a.usd)} (the PC will ask for this when it gets there)` }),
    a.mismatch ? el('span', { class: 'alabel warn', text: mismatchLine(a) }) : null,
    !a.ready ? null : el('button', { type: 'button', class: 'primary', 'data-approve': a.stage, 'data-usd': a.usd, text: `Approve ${fmtUsd(a.usd)}`,
      onclick: () => act(async () => {
        // The amount written is the one on this button, and only if it is still what the PC asks for.
        const chk = approvalAtPress(req, a.stage, a.usd);
        if (!chk.ok) {
          memo.delete('work');
          throw new Req.RequestError(chk.reason === 'changed' ? `The amount changed to ${fmtUsd(chk.usd)}: nothing approved. Press Approve again.` : 'The PC is not asking for this approval now.');
        }
        await store.updateRequest(reqId, Req.approve(a.stage, chk.usd));
      }) }),
    // A drone-led tour needs its drone film: no "continue without"; the runner's own line instead.
    a.stage === 'drone' && droneRequired(req)
      ? el('span', { class: 'alabel', text: (req.stages || []).find((s) => s.key === 'drone')?.detail || 'This tour needs its drone film (drone-led).' })
      : el('button', { type: 'button', class: 'ghost', 'data-skip': a.stage, text: `Continue without ${a.stage === 'clips' ? 'clips' : 'the drone'}`,
        onclick: () => act(() => store.updateRequest(reqId, Req.skip(a.stage, req.skipStages))) }))));
  const ol = $('nt-stages');
  ol.replaceChildren(...progressStages(req).map((s) => el('li', { class: `stage ${String(s.state || 'pending').replace(/[^a-z]/g, '')}` },
    el('span', { class: 'sicon', text: STAGE_ICON[s.state] || '○' }),
    el('span', { class: 'slabel', text: s.label || s.key }),
    s.progress != null && s.state === 'running' ? el('span', { class: 'sprog', text: `${Math.round(Math.max(0, Math.min(1, +s.progress)) * 100)}%` }) : null,
    s.detail ? el('span', { class: 'sdetail', text: s.detail }) : null)));
  const err = $('nt-error');
  err.hidden = !['error', 'cancelled'].includes(ph.phase);
  err.textContent = ph.phase === 'error' ? `Stopped${ph.error.stage ? ` at ${ph.error.stage}` : ''}: ${ph.error.message || ''}`
    : ph.phase === 'cancelled' ? 'Cancelled. Resume keeps what is already done: route, stops, rail, narration.' : '';
  err.classList.toggle('err', ph.phase === 'error');
  $('nt-cancel').hidden = ph.phase !== 'working';
  $('nt-cancel').disabled = !ph.canCancel || busy;
  $('nt-resume').hidden = !ph.canResume;
  $('nt-resume').disabled = busy || offline;
  $('nt-resume').textContent = offline ? 'Resume (the PC must be on)' : 'Resume';
  $('nt-new').hidden = ph.phase !== 'cancelled';
  $('nt-open').hidden = ph.phase !== 'done' || !req.result?.slug;
}

// --- the map (MapLibre, loaded when the screen first shows) -------------------------------------

async function loadMap() {
  try {
    const { createTourMap } = await import('./map.js');
    map = await createTourMap($('nt-map'), { onMarker: (id) => document.querySelector(`#nt-list li[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }) });
    fitEnds();
    render();
  } catch (e) {
    $('nt-map-msg').hidden = false;
    $('nt-map-msg').textContent = `The map could not load (${e?.message || e}). The form works without it.`;
  }
}

/** Last request, for "resume" (the New tour screen opens on it when there is no id in the URL). */
export function lastRequestId() {
  try { return localStorage.getItem(LAST_KEY); } catch { return null; }
}
