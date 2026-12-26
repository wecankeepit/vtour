import assert from 'node:assert/strict';
import test from 'node:test';

import { createAutopilot, turnAhead } from './autopilot.js';
import { createController, STEP_S, step } from './controller.js';
import { estimateSeconds, narrationText } from './narration.js';
import { indexRail } from './rail.js';

function rail(headings) {
  const samples = headings.map((h, i) => ({ s: i * 5, lat: 39.28 + i * 0.00004, lon: -76.6, heading: h, groundM: 5, groundEllM: -28 }));
  return indexRail({ title: 't', samples, stops: [], heightDatum: { geoidOffsetM: -33 } });
}

test('narration prefers a generated summary, else title, caption and story without repeats', () => {
  assert.equal(narrationText({ title: 'A', story: 'S', spoken: { text: 'Generated.' } }), 'Generated.');
  assert.equal(narrationText({ title: 'Fort', caption: 'Built 1798.', story: 'Built 1798. Stars.' }), 'Fort. Built 1798. Stars.');
  assert.equal(narrationText({ title: 'Mill', caption: 'Four generations', story: 'The mill ran.' }), 'Mill. Four generations. The mill ran.');
  assert.ok(estimateSeconds('one two three') >= 4);
});

test('turnAhead sees a coming 90 degree turn and autopilot slows for it', () => {
  const straight = rail(Array(60).fill(0));
  const turning = rail([...Array(20).fill(0), ...Array(40).fill(90)]);
  assert.equal(turnAhead(straight, 0, 60), 0);
  assert.equal(turnAhead(turning, 60, 60), 90);
  const c1 = createController(straight, { speed: 0 });
  const c2 = createController(turning, { speed: 0 });
  c2.s = 60;
  const a1 = createAutopilot(straight);
  const a2 = createAutopilot(turning);
  a1.toggle();
  a2.toggle();
  a1.update(c1, false, () => {});
  a2.update(c2, false, () => {});
  assert.equal(c1.targetSpeed, 8);
  assert.equal(c2.targetSpeed, 3);
});

test('autopilot leaves a stop only once narration is done', () => {
  const r = indexRail({ title: 't', samples: Array.from({ length: 200 }, (_, i) => ({ s: i * 5, lat: 39.28 + i * 0.00004, lon: -76.6, heading: 0, groundM: 5, groundEllM: -28 })),
    stops: [{ id: 'x', title: 'X', s: 100, bearingFromRail: 90 }], heightDatum: {} });
  const c = createController(r, { speed: 8 });
  const ap = createAutopilot(r);
  ap.toggle();
  let resumed = 0;
  for (let t = 0; t < 120 && c.dwell?.phase !== 'hold'; t += STEP_S) {
    ap.update(c, false, () => resumed++);
    step(c, STEP_S, t);
  }
  assert.equal(c.dwell?.phase, 'hold');
  ap.update(c, false, () => resumed++);
  assert.equal(resumed, 0);
  ap.update(c, true, () => resumed++);
  assert.equal(resumed, 1);
});
