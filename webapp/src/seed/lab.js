// The seedlab review page (?seedlab=<case> or #seedlab/<case>): the owner judges the seeding dry run by eye.
// Per case: the search area, A and B, every candidate by score, the three route alternatives and the live
// tour's stops as a fourth choice, with a side list of the shown choice's stops and totals. Cases sharing A
// and B (the LA pair) flip on the same view (F). Nothing here touches the wizard or the player.
// Data: seedlab/index.json and seedlab/<case>/{candidates,routes}.json (firebase.js seedSource).

import { seedSource } from '../firebase.js';
import { caseOf, indexOf, pairsOf, caseFromUrl, caseLabel, promptShort, totalsOf, estimateLines, fmtDur, fmtLen, fmtNum, CHOICES } from './model.js';

const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {
  const d = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'text') d.textContent = String(v);
    else if (k === 'class') d.className = v;
    else if (k.startsWith('on')) d.addEventListener(k.slice(2), v);
    else d.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) d.append(c);
  return d;
};

/**
 * Replace a node's children, leaving out null, undefined and false (replaceChildren would print them as the
 * text "null"; seen live on the route panel, 2026-11-25).
 */
const fill = (node, ...kids) => node.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

let started = false;
let src = null;
let netRef = null;
let index = [];
let pairs = new Map();
let map = null;
let theCase = null;
let caseId = '';
let shownKey = 'interesting';
let faint = true;
let loadSeq = 0;
const state = { loaded: false, error: '' }; // for checks (window.__seedlab)

async function getJson(p) {
  try {
    const u = await src.url(p);
    return netRef ? await netRef.json(u, { priority: 0, label: `seedlab ${p}`, init: { cache: 'no-cache' } }) : await (await fetch(u, { cache: 'no-cache' })).json();
  } catch (e) {
    if (/not[-_ ]?found|404/i.test(String(e?.code || e?.message || e))) return null;
    throw e;
  }
}

function setUrl(id) {
  const q = new URLSearchParams(location.search);
  q.set('seedlab', id);
  history.replaceState(null, '', `${location.pathname}?${q}${location.hash.startsWith('#seedlab') ? '' : location.hash}`);
}

function msg(text, err = false) {
  $('sl-msg').textContent = text || '';
  $('sl-msg').classList.toggle('err', err);
}

/** Show the page (main.js on the seedlab route). net: the app's fetcher. */
export async function showSeedlab({ net = null } = {}) {
  netRef = net;
  const want = caseFromUrl(location.search, location.hash);
  if (!started) {
    started = true;
    window.__seedlab = { state, get case() { return theCase; }, get shown() { return shownKey; }, map: () => map, show: (k) => showChoice(k), flip: () => flip(), open: (id) => openCase(id) };
    $('sl-case').addEventListener('change', () => openCase($('sl-case').value));
    $('sl-faint').addEventListener('change', () => { faint = $('sl-faint').checked; map?.show(shownKey, { faint }); });
    window.addEventListener('keydown', (e) => {
      if ($('seedlab').hidden || e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.('input, textarea, select')) return;
      const k = e.key.toLowerCase();
      const n = +k;
      if (n >= 1 && n <= 9 && theCase?.choices[n - 1]) showChoice(theCase.choices[n - 1].key); // in the list's order
      else if (k === 'f') flip();
      else return;
      e.preventDefault();
    });
    try {
      src = await seedSource(net);
      index = indexOf(await getJson('index.json'));
    } catch (e) {
      msg(`The dry run's case list could not load: ${e?.message || e}`, true);
      state.error = String(e?.message || e);
      return;
    }
    pairs = pairsOf(index);
    fill($('sl-case'), ...index.map((e) => el('option', { value: e.case, text: caseLabel(e) })));
    if (!index.length) {
      msg('No cases yet: nothing is uploaded under seedlab/ (engine/seedlab_upload.py).', true);
      return;
    }
    try {
      const { createRouteChoiceMap } = await import('./routeMap.js');
      map = await createRouteChoiceMap($('sl-map'), { onShow: (k) => { shownKey = k; renderSide(); } });
    } catch (e) {
      msg(`The map could not load (${e?.message || e}); the lists still work.`, true);
    }
  }
  const id = index.some((e) => e.case === want) ? want : caseId || index[0]?.case;
  if (id && id !== caseId) await openCase(id);
}

async function openCase(id, { keepView = false } = {}) {
  const seq = ++loadSeq;
  caseId = id;
  $('sl-case').value = id;
  setUrl(id);
  msg('Loading…');
  let c;
  try {
    const [cands, routes] = await Promise.all([getJson(`${id}/candidates.json`), getJson(`${id}/routes.json`)]);
    if (seq !== loadSeq) return;
    if (!cands) throw new Error(`${id}/candidates.json is not there`);
    c = caseOf(cands, routes);
    c.id = c.id || id;
  } catch (e) {
    if (seq !== loadSeq) return;
    msg(`Case ${id} could not load: ${e?.message || e}`, true);
    state.error = String(e?.message || e);
    return;
  }
  theCase = c;
  if (!c.choices.some((x) => x.key === shownKey)) shownKey = c.choices[0]?.key ?? null;
  map?.setCase(c, { fit: !keepView });
  map?.setChoices(c.choices);
  if (shownKey) map?.show(shownKey, { faint });
  // The same A and B under other prompts: a button each, this one pressed; F goes to the next.
  const group = groupOf(id);
  $('sl-flip').hidden = group.length < 2;
  fill($('sl-flip'), ...(group.length < 2 ? [] : group.map((g) => {
    const e = index.find((x) => x.case === g);
    return el('button', { type: 'button', class: `sl-fl${g === id ? ' on' : ''}`, 'aria-pressed': String(g === id), 'data-case': g, title: e?.prompt || 'no prompt',
      onclick: () => { if (g !== caseId) openCase(g, { keepView: true }); } }, promptShort(e));
  })));
  msg(routes0(c) ? '' : 'No routes.json for this case yet: candidates only.');
  renderSide();
  state.loaded = true;
  state.error = '';
}
const routes0 = (c) => c.choices.some((x) => !x.live);

/** The cases sharing this case's A and B, in the switcher's order (this one included). */
function groupOf(id) {
  const g = new Set([id, ...(pairs.get(id) || [])]);
  return index.map((e) => e.case).filter((c) => g.has(c));
}

/** F: the next case with the same A and B, on the same view. */
function flip() {
  const g = groupOf(caseId);
  if (g.length > 1) openCase(g[(g.indexOf(caseId) + 1) % g.length], { keepView: true });
}

function showChoice(key) {
  shownKey = key;
  if (map) map.show(key, { faint });
  else renderSide();
}

/** routes.json's excludedByMonotone (one place {name, why}, a list of them, or a string) as a line. */
function excludedText(x) {
  const one = (p) => (p && typeof p === 'object' ? `${p.name || p.id || 'a place'}${p.why ? ` (${p.why})` : ''}` : String(p));
  return (Array.isArray(x) ? x : [x]).filter((p) => p != null && p !== '').map(one).join('; ');
}

function renderSide() {
  const c = theCase;
  if (!c) return;
  const e = index.find((x) => x.case === caseId);
  const atlas = c.candidates.filter((x) => x.atlasObscura).length;
  fill($('sl-info'), 
    el('div', { class: 'sl-ends', text: `${c.from?.label || 'A'} → ${c.to?.label || 'B'}` }),
    el('div', { class: 'sl-prompt', text: c.prompt ? `Prompt: “${c.prompt}”` : 'No prompt (the default ranking)' }),
    el('div', { class: 'sl-meta', text: [c.mode, `${c.candidates.length} candidates`, atlas ? `${atlas} Atlas Obscura` : '', c.area.factor ? `area ${fmtNum(c.area.factor)}× around A–B` : '',
      c.directS != null ? `direct ${fmtDur(c.directS)}${c.directM != null ? `, ${fmtLen(c.directM)}` : ''}` : '', e?.updatedAt ? `run ${e.updatedAt.slice(0, 16).replace('T', ' ')}` : ''].filter(Boolean).join(' · ') }));
  // The plan: the prompt's criteria and what judged each (plainly marked when nothing could), stops wanted,
  // how fame was weighted, the rest.
  const pv = c.planView;
  fill($('sl-plan'), ...(!pv ? [] : [
    pv.criteria.length ? el('div', { class: 'sl-crit-h', text: `Criteria${pv.unjudged ? ` · ${pv.unjudged} nothing could judge` : ''}` }) : null,
    pv.criteria.length ? el('ul', { class: 'sl-crit' }, ...pv.criteria.map((k) => el('li', { class: k.unjudged ? 'unjudged' : null },
      el('span', { class: 'sl-crit-t', text: k.text }),
      el('span', { class: 'sl-crit-by', text: k.unjudged ? (k.judgedBy ? `NOT JUDGED but in part: ${k.judgedBy}` : 'not judged: nothing could judge this') : `judged by ${k.judgedBy}` })))) : null,
    el('dl', { class: 'sl-tot sl-plandl' }, ...[
      ...(pv.stopsWanted != null ? [['Stops wanted', fmtNum(pv.stopsWanted)]] : []),
      ...pv.fame.map((x) => [x.label, x.value]),
      ...pv.other.map((x) => [x.label, x.value]),
    ].flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })])),
  ].filter(Boolean)));
  // The run: what the paid grading moved in the top, the lines left out, the sources, how routes were chosen.
  const mv = c.moves;
  const det = (title, ...body) => el('details', { class: 'sl-det' }, el('summary', { text: title }), ...body);
  const names = (list) => el('p', { class: 'sl-names', text: list.map((x) => x.name).join(' · ') || '—' });
  const dl = (rows) => el('dl', { class: 'sl-tot' }, ...rows.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })]));
  fill($('sl-run'), ...[
    mv ? det(`Grading moved ${mv.entered.length} of the free top ${mv.n}`, el('div', { class: 'sl-meta', text: `In the top ${mv.n} after grading, not before:` }), names(mv.entered),
      el('div', { class: 'sl-meta', text: 'Out of it after grading:' }), names(mv.left)) : null,
    c.droppedLines.length ? det(`Left out as lines: ${c.droppedLines.length}`, names(c.droppedLines.map((x) => ({ name: `${x.name}${x.kind ? ` (${x.kind})` : ''}` })))) : null,
    c.sources ? det('Sources', dl(estimateLines(c.sources).map((x) => [x.label, x.value]))) : null,
    c.routing.times || c.routing.rules ? det('How the routes were chosen', dl([
      ...(c.routing.times ? [['Times', c.routing.times]] : []),
      ...estimateLines(c.routing.timesAbout || {}).map((x) => [x.label, x.value]),
      ...(c.routing.pool != null ? [['Pool', `${fmtNum(c.routing.pool)} best candidates`]] : []),
      ...(c.routing.spacingM != null ? [['Spacing', fmtLen(c.routing.spacingM)]] : []),
      ...estimateLines(c.routing.rules || {}).map((x) => [x.label, x.value]),
    ])) : null,
  ].filter(Boolean));
  // The choices: a button each (1–5), coloured as on the map.
  fill($('sl-choices'), ...c.choices.map((ch, i) => el('button', { type: 'button', class: `sl-choice${ch.key === shownKey ? ' on' : ''}`, 'data-key': ch.key, 'aria-pressed': String(ch.key === shownKey),
    title: `${ch.label}${ch.rule ? `: ${ch.rule}` : ''} (${i + 1})`, onclick: () => showChoice(ch.key) },
  el('span', { class: 'sl-sw', style: `background:${ch.color}` }), `${ch.label}${ch.budget != null ? ` · ${fmtNum(ch.budget)}×` : ''}${ch.sameAs ? ' (same)' : ''}`)));
  // All choices side by side: time, length, against direct, interest, stops.
  const head = el('tr', {}, ...['', 'drive', 'w/ spurs', 'length', '× direct', 'interest', 'stops'].map((t) => el('th', { text: t })));
  const rows = c.choices.map((ch) => {
    const t = totalsOf(ch, c);
    if (ch.sameAs) {
      return el('tr', { class: ch.key === shownKey ? 'on' : null, onclick: () => showChoice(ch.key) },
        el('td', {}, el('span', { class: 'sl-sw', style: `background:${ch.color}` }), ch.label), el('td', { colspan: 6, class: 'sl-same', text: `same as ${ch.sameLabel}` }));
    }
    return el('tr', { class: ch.key === shownKey ? 'on' : null, onclick: () => showChoice(ch.key) },
      el('td', {}, el('span', { class: 'sl-sw', style: `background:${ch.color}` }), ch.label), el('td', { text: t.time || '—' }), el('td', { text: fmtDur(ch.lineS) || '—' }), el('td', { text: t.length || '—' }),
      el('td', { text: t.ratio != null ? `${t.ratio.toFixed(2)}×` : '—' }), el('td', { text: ch.interest != null ? fmtNum(ch.interest) : '—' }), el('td', { text: ch.stops.length }));
  });
  fill($('sl-compare'), el('thead', {}, head), el('tbody', {}, ...rows));
  // The shown choice: its stops in order, then its totals and estimates.
  const ch = c.choices.find((x) => x.key === shownKey);
  const box = $('sl-detail');
  if (!ch) {
    fill(box, el('p', { class: 'note', text: 'No route choices in this case.' }));
    return;
  }
  const t = totalsOf(ch, c);
  const stops = el('ol', { class: 'sl-stops' }, ...ch.stops.map((s, i) => el('li', { onclick: () => map?.focus(s) },
    el('span', { class: 'sl-n', style: `background:${ch.color}`, text: i + 1 }),
    el('span', { class: 'sl-sname' }, s.name, s.slack ? el('span', { class: 'sl-badge', text: 'let in by the start slack' }) : null,
      s.matched === false ? el('span', { class: 'sl-badge dim', text: 'not among the candidates' }) : null),
    el('span', { class: 'sl-snums', text: [s.kind, s.score != null ? `score ${fmtNum(s.score)}` : '', s.grade ? `grade ${s.grade}` : '',
      s.interest != null && s.interest !== s.score ? `counts ${fmtNum(s.interest)}` : '',
      s.addedS != null ? `+${fmtDur(s.addedS)}` : '', s.toBS != null ? `${fmtDur(s.toBS)} to B` : '',
      s.approach === 'spur' ? `foot spur ${fmtLen(s.spurM)}` : s.approach === 'short' ? `stops ${fmtLen(s.reachM)} short (${fmtLen(s.spurM)} on foot)` : ''].filter(Boolean).join(' · ') }))));
  const tot = [
    ['Drive', [t.time, t.length].filter(Boolean).join(', ') || '—'],
    ['Against direct', [t.vsTime, t.vsLength].filter(Boolean).join(', ') || '—'],
    ...(ch.lineS != null || ch.lineM != null ? [['With foot spurs', [fmtDur(ch.lineS), fmtLen(ch.lineM)].filter(Boolean).join(', ')]] : []),
    ['Interest', ch.interest != null ? fmtNum(ch.interest) : '—'],
    ...(ch.budget != null ? [['Budget', `${fmtNum(ch.budget)}× the direct time`]] : []),
    ...(ch.startSlackS != null ? [['Start slack', `the first stop may be up to ${fmtDur(ch.startSlackS)} farther from B than A`]] : []),
    ...(ch.excludedByMonotone ? [['Left out (each stop closer to B)', excludedText(ch.excludedByMonotone)]] : []),
    ...(ch.detour != null ? [['Detour', `${fmtNum(ch.detour)}× the direct drive`]] : []),
    ...(ch.monotone != null ? [['Every stop closer to B', ch.monotone ? 'yes' : 'no']] : []),
    ...estimateLines(ch.estimates).map((x) => [x.label, x.value]),
  ];
  fill(box, 
    el('h2', {}, el('span', { class: 'sl-sw', style: `background:${ch.color}` }), ch.live ? 'The live tour’s stops now' : `${ch.label} route`),
    ch.rule ? el('p', { class: 'sl-rule', text: ch.rule }) : null,
    ch.note ? el('p', { class: 'sl-same', text: ch.note }) : null,
    ch.sameAs ? el('p', { class: 'sl-same', text: `The same route as ${ch.sameLabel}: drawn once, as that one.` }) : null,
    ch.stops.length ? stops : el('p', { class: 'note', text: 'No stops.' }),
    ch.live && !ch.line.length ? el('p', { class: 'note', text: 'Its stops only (the live route is not drawn).' }) : null,
    el('dl', { class: 'sl-tot' }, ...tot.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })])));
}

export { CHOICES };

/** Checks only: render the side panel for a case and a shown choice, without loading anything or a map. */
export function renderForTest(c, { id = c.id, shown, list = [] } = {}) {
  theCase = c;
  caseId = id;
  index = list;
  shownKey = shown ?? c.choices[0]?.key ?? null;
  map = null;
  renderSide();
}
