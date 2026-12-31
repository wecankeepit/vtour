import assert from 'node:assert/strict';
import test from 'node:test';
import { browserPath, drawFlags, sandboxFlags } from '../scripts/browser.mjs';

const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';

test('Windows keeps Edge and Direct3D 11', () => {
  assert.equal(browserPath('win32', {}, () => true), EDGE);
  assert.equal(browserPath('win32', {}, () => false), EDGE);
  assert.deepEqual(drawFlags({}, 'win32', {}), ['--use-angle=d3d11']);
  assert.deepEqual(drawFlags({ heavy: true }, 'win32', {}), ['--use-angle=d3d11']);
  assert.deepEqual(sandboxFlags('win32', undefined), []);
});

test('Linux and macOS take the browser that is there, or the one named', () => {
  assert.equal(browserPath('linux', {}, (p) => p === '/usr/bin/chromium'), '/usr/bin/chromium');
  assert.match(browserPath('darwin', {}, (p) => p.includes('Edge')), /Microsoft Edge$/);
  assert.equal(browserPath('darwin', { JE_CHROME: '/x/chrome' }, () => true), '/x/chrome');
  assert.ok(drawFlags({ heavy: true }, 'linux', {}).includes('--use-angle=vulkan'));
  assert.ok(drawFlags({ heavy: true }, 'darwin', {}).includes('--use-angle=metal'));
  assert.ok(drawFlags({}, 'darwin', { JE_ANGLE: 'swiftshader' }).includes('--use-angle=swiftshader'));
});

test('only root on Linux runs without the sandbox', () => {
  assert.deepEqual(sandboxFlags('linux', 0), ['--no-sandbox']);
  assert.deepEqual(sandboxFlags('linux', 1000), []);
  assert.deepEqual(sandboxFlags('darwin', 0), []);
});
