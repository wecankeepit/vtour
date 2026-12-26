import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import * as Req from '../src/gen/request.js';
import { gradeBadge, sourceTextShown, rankerLine, templateWhy, ordered } from '../src/gen/state.js';

const FORM = { from: { text: 'Canton', lat: 39.28, lon: -76.58 }, to: { text: 'Pagoda', lat: 39.286, lon: -76.58 }, mode: 'walk', prompt: 'old mills', stopCount: 4 };

test('ranker on the request: Graded by default, written explicitly; Standard always written as "minilm"', () => {
  // Graded (the default since 2026-11-18): "grades" on every write, so the request means the same
  // whether the runner's own default is still the free ranker or already grades.
  assert.equal(Req.newRequest(FORM).ranker, 'grades', 'nothing chosen: the default, Graded');
  assert.equal(Req.newRequest({ ...FORM, ranker: 'grades' }).ranker, 'grades');
  assert.equal(Req.askAgain({ ...FORM, ranker: 'grades' }).ranker, 'grades');
  assert.equal(Req.askAgain(FORM).ranker, 'grades');
  // Standard: "minilm", on a new request and on ask again alike.
  assert.equal(Req.newRequest({ ...FORM, ranker: 'standard' }).ranker, 'minilm');
  assert.equal(Req.askAgain({ ...FORM, ranker: 'standard' }).ranker, 'minilm');
  assert.equal(Req.newRequest({ ...FORM, ranker: 'nonsense' }).ranker, 'grades', 'anything else: the default');
  for (const r of ['grades', 'standard', undefined, 'x']) assert.ok(Req.RANKERS.includes(Req.rankerField(r)), String(r));
});

test('the Ranking select lists Graded first and selected; Standard second', () => {
  const html = fs.readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const sel = /<select id="nt-ranker">([\s\S]*?)<\/select>/.exec(html)[1];
  const opts = [...sel.matchAll(/<option value="(\w+)"( selected)?>([^<]*)<\/option>/g)].map((m) => [m[1], !!m[2], m[3]]);
  assert.deepEqual(opts, [['grades', true, 'Graded, with reasons (about 1 to 6 cents)'], ['standard', false, 'Standard (free)']]);
  const screens = fs.readFileSync(new URL('../src/gen/screens.js', import.meta.url), 'utf8');
  assert.match(screens, /const RANKER_DEFAULT = 'grades';/, 'the screen resets to Graded on every open');
});

test('the rules allow ranker on create and update, as "grades" or "minilm" only', () => {
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /hasOnly\(\['v', 'createdAt', 'updatedAt', 'from', 'to', 'mode', 'prompt', 'stopCount', 'status', 'cancel', 'ranker'[,\]]/);
  assert.match(rules, /'selectedStopIds', 'selectedAlternative', 'approvals', 'approval', 'skipStages', 'cancel', 'updatedAt', 'ranker'[,\]]/);
  assert.match(rules, /\(!\('ranker' in d\) \|\| d\.ranker in \['grades', 'minilm'\]\)/);
  assert.deepEqual(Req.RANKERS, ['grades', 'minilm'], 'the app’s list matches the rules’');
});

test('grade badge: the letters, coloured by the worse one (A/B green, C amber, D/F grey)', () => {
  const tone = (g) => gradeBadge(g)?.tone ?? null;
  assert.equal(gradeBadge('AB').text, 'AB');
  assert.equal(gradeBadge('AB').title, 'Graded A, then B');
  assert.equal(tone('AB'), 'good');
  assert.equal(tone('A'), 'good');
  assert.equal(gradeBadge('A').title, 'Graded A');
  assert.equal(tone('BC'), 'warn');
  assert.equal(tone('CA'), 'warn', 'the worse letter decides, whichever round');
  assert.equal(tone('AD'), 'dim');
  assert.equal(tone('F'), 'dim');
  assert.equal(gradeBadge(' ab ').text, 'AB');
  // The runner writes "–" for a round with no letter.
  assert.equal(gradeBadge('–B').text, '–B');
  assert.equal(tone('–B'), 'good');
  assert.equal(gradeBadge('–B').title, 'Graded no letter, then B');
  assert.equal(gradeBadge('-C').text, '–C', 'a hyphen reads as the dash');
  for (const bad of [undefined, null, '', '–', '––', 'ABC', 'A+', 'G', 7, '<b>']) assert.equal(gradeBadge(bad), null, String(bad));
});

test('source text: offered only when it says something the paragraph does not', () => {
  assert.equal(sourceTextShown({ blurb: 'What it is.', sourceBlurb: 'The source says more.' }), 'The source says more.');
  assert.equal(sourceTextShown({ blurb: 'Same  text.', sourceBlurb: 'same text.' }), null);
  assert.equal(sourceTextShown({ blurb: 'Only ours.' }), null);
  assert.equal(sourceTextShown({ sourceBlurb: '   ' }), null);
});

test('the ranker line: the model and what this request has spent so far; on a fallback, why the standard ranking was used', () => {
  assert.equal(rankerLine(undefined), '', 'an old request');
  assert.equal(rankerLine({ used: 'grades', asked: 'grades', usd: 0.031, fallback: null, model: 'gemini-flash-lite' }), 'Graded by gemini-flash-lite: $0.03 so far for this request');
  assert.equal(rankerLine({ used: 'grades', asked: 'grades', usd: 0.002, fallback: null, model: 'm' }), 'Graded by m: under $0.01 so far for this request');
  // On any fallback used is "minilm" and model is still set; usd is the request's running total.
  assert.equal(rankerLine({ used: 'minilm', asked: 'grades', usd: 0, fallback: 'day-cap', model: 'm' }), 'Standard ranking used: the day’s ranking budget is spent');
  assert.equal(rankerLine({ used: 'minilm', asked: 'grades', usd: 0.25, fallback: 'cap', model: 'm' }),
    'Standard ranking used: this request’s ranking cap was reached, or the PC allows no spending ($0.25 spent so far on this request)');
  assert.equal(rankerLine({ used: 'minilm', asked: 'grades', usd: 0.02, fallback: 'error', model: 'm' }), 'Standard ranking used: the graded ranking failed ($0.02 spent so far on this request)');
  assert.equal(rankerLine({ used: 'minilm', asked: 'grades', usd: 0, fallback: 'no-key', model: 'm' }), 'Standard ranking used: the PC has no key for the graded ranking');
  assert.equal(rankerLine({ used: 'minilm', fallback: 'something-new' }), 'Standard ranking used: the graded ranking was not available');
  assert.equal(rankerLine({ used: 'minilm', asked: null, usd: 0, fallback: null, model: null }), '', 'the standard ranker as asked: nothing to say');
  assert.equal(rankerLine({ used: 'minilm', asked: 'minilm', usd: 0.04, fallback: null, model: null }), '', 'grades turned off again: nothing (the list is the standard one)');
});

// A request document as the runner writes it (engine/tourstops.py rows, engine/tourd.py rankerInfo),
// faked here: no paid request is sent to test this.
const DOC = {
  ranker: 'grades',
  rankerInfo: { used: 'grades', asked: 'grades', usd: 0.0412, fallback: null, model: 'gemini-2.5-flash-lite' },
  candidates: [
    { id: 'w1', title: 'Canton Hall', s: 300, blurb: 'A former mill hall that now hosts the neighbourhood meetings.', sourceBlurb: 'Canton Hall is a building in Baltimore.',
      grades: 'AB', whyFromModel: true, why: 'Its text ties it to the mill workers the request asks about (40 m off the route)' },
    { id: 'w2', title: 'Mill Centre', s: 120, blurb: 'Studios in an old cotton mill.', sourceBlurb: 'Studios in an old cotton mill.', grades: '–C', whyFromModel: false,
      why: 'Only a minor link to "old mills": a mill building on the way (12 m off the route)' },
    { id: 'w3', title: 'Corner store', s: 500, blurb: 'A shop.', grades: 'DF', whyFromModel: false, why: 'No real link to "old mills" in its article (graded D/F)' },
  ],
};

test('a faked graded request document: badges, paragraphs, source text, template why lines and the line under the list', () => {
  const rows = ordered(DOC.candidates).map((c) => ({ id: c.id, badge: gradeBadge(c.grades), src: sourceTextShown(c), tmpl: templateWhy(c) }));
  assert.deepEqual(rows.map((r) => r.id), ['w2', 'w1', 'w3'], 'route order');
  assert.deepEqual(rows.map((r) => [r.badge.text, r.badge.tone]), [['–C', 'warn'], ['AB', 'good'], ['DF', 'dim']]);
  assert.deepEqual(rows.map((r) => r.src), [null, 'Canton Hall is a building in Baltimore.', null], 'source text only where it differs');
  assert.deepEqual(rows.map((r) => r.tmpl), [true, false, true], 'the template why lines (lighter)');
  assert.equal(rankerLine(DOC.rankerInfo), 'Graded by gemini-2.5-flash-lite: $0.04 so far for this request');
  // The same request after a fallback on Ask again: no grades on the rows, the standard list.
  const after = { ...DOC, rankerInfo: { ...DOC.rankerInfo, used: 'minilm', fallback: 'cap', usd: 0.25 },
    candidates: DOC.candidates.map(({ grades, whyFromModel, sourceBlurb, ...c }) => c) };
  assert.ok(after.candidates.every((c) => gradeBadge(c.grades) === null && !templateWhy(c) && sourceTextShown(c) === null));
  assert.match(rankerLine(after.rankerInfo), /^Standard ranking used: this request’s ranking cap was reached/);
});
