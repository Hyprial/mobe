/**
 * Self-test for check_gui_webview_floor.mjs. It needs `npm --prefix gui ci`
 * (TypeScript and @mdn/browser-compat-data come from gui/node_modules) and runs
 * in the gate's gui-unit job next to the gate itself.
 *
 * Each case type-checks a small fixture program with the GUI's lib set and a
 * fixed floor, so the verdicts do not move when the repository floor does.
 * The dev connection.ts form of #1373 must fail and its replacement must pass.
 */
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import {
  compareVersions, loadFloor, loadToolchain, scanGui, scanProgram, supportedAt,
} from './check_gui_webview_floor.mjs';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const GUI_DIR = join(REPO_ROOT, 'gui');
const { ts, bcd } = loadToolchain(GUI_DIR);
const FLOOR = { chrome: '113', webview_android: '113', safari: '16', safari_ios: '16' };
const OLD_WEBKIT = { ...FLOOR, safari: '15', safari_ios: '15' };

function scan(source, floor = FLOOR) {
  const dir = mkdtempSync(join(tmpdir(), 'webview-floor-'));
  try {
    const file = join(dir, 'case.ts');
    writeFileSync(file, source);
    const program = ts.createProgram([file], {
      target: ts.ScriptTarget.ES2022, lib: ['lib.es2022.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
      strict: true, noEmit: true, types: [],
    });
    return scanProgram({ ts, bcd, floor, program, files: [file], root: dir }).map(v => v.api);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test('the #1373 combinator fails and the local replacement passes', () => {
  assert.deepEqual(scan(`
    export function link(signal: AbortSignal, lifetime: AbortController) {
      return AbortSignal.any([signal, lifetime.signal]);
    }`), ['AbortSignal.any']);
  assert.deepEqual(scan(`
    export function link(first: AbortSignal, second: AbortSignal) {
      const linked = new AbortController();
      const abort = () => linked.abort();
      first.addEventListener('abort', abort, { once: true });
      second.addEventListener('abort', abort, { once: true });
      return linked.signal;
    }`), []);
});

test('a local name that shadows a global is not a platform use', () => {
  assert.deepEqual(scan(`
    const AbortSignal = { any(signals: unknown[]) { return signals[0]; } };
    export const first = AbortSignal.any([1]);`), []);
});

test('static, instance and global members are checked against the floor', () => {
  const source = `
    export const own = Object.hasOwn({ a: 1 }, 'a');
    export const last = [1, 2].at(-1);
    export const id = crypto.randomUUID();
    export const copy = structuredClone({ a: 1 });`;
  assert.deepEqual(scan(source), []);
  assert.deepEqual(scan(source, OLD_WEBKIT).sort(),
    ['Array.prototype.at', 'Crypto.prototype.randomUUID', 'Object.hasOwn', 'structuredClone']);
});

test('a partial implementation counts, a later removal ends support', () => {
  assert.deepEqual(scan('export const t = AbortSignal.timeout(1);'), []);
  assert.deepEqual(scan('export const t = AbortSignal.timeout(1);', { ...FLOOR, chrome: '100' }),
    ['AbortSignal.timeout']);
  assert.equal(supportedAt([{ version_added: '124' }, { version_added: '103', partial_implementation: true, version_removed: '124' }], '113'), true);
  assert.equal(supportedAt([{ version_added: '10', version_removed: '20' }], '25'), false);
  assert.equal(supportedAt([{ version_added: '90', flags: [{}] }], '113'), false);
  assert.equal(supportedAt([{ version_added: '90', prefix: 'webkit' }], '113'), false);
  assert.equal(supportedAt([{ version_added: '≤79' }], '113'), true);
  assert.equal(supportedAt([{ version_added: true }], '1'), true);
  assert.equal(supportedAt([{ version_added: null }], '113'), false);
  assert.equal(supportedAt([{ version_added: 'preview' }], '113'), false);
  assert.equal(supportedAt(undefined, '113'), false);
});

test('versions compare numerically by segment', () => {
  assert.ok(compareVersions('17.4', '16') > 0);
  assert.ok(compareVersions('15.4', '16') < 0);
  assert.equal(compareVersions('16', '16.0'), 0);
  assert.ok(compareVersions('116', '113') > 0);
});

test('the floor file must name every browser with a basis', () => {
  const dir = mkdtempSync(join(tmpdir(), 'webview-floor-json-'));
  try {
    const path = join(dir, 'floor.json');
    writeFileSync(path, JSON.stringify({ browsers: { chrome: '113' }, basis: { chrome: 'x' } }));
    assert.throws(() => loadFloor(path), /webview_android/);
    const browsers = { chrome: '113', webview_android: '113', safari: '16', safari_ios: '16' };
    writeFileSync(path, JSON.stringify({ browsers, basis: { chrome: 'a', webview_android: 'b', safari: 'c' } }));
    assert.throws(() => loadFloor(path), /basis\.safari_ios/);
    writeFileSync(path, JSON.stringify({ browsers, basis: { chrome: 'a', webview_android: 'b', safari: 'c', safari_ios: 'd' } }));
    assert.deepEqual(loadFloor(path), browsers);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('the repository GUI passes and a planted #1373 use fails it', () => {
  const floorPath = join(REPO_ROOT, 'scripts', 'ci', 'gui-webview-floor.json');
  assert.deepEqual(scanGui({ guiDir: GUI_DIR, floorPath }).violations, []);
  const dir = mkdtempSync(join(tmpdir(), 'webview-floor-gui-'));
  try {
    const gui = join(dir, 'gui');
    mkdirSync(join(gui, 'src'), { recursive: true });
    writeFileSync(join(gui, 'package.json'), '{}');
    writeFileSync(join(gui, 'tsconfig.json'), JSON.stringify({
      compilerOptions: { target: 'ES2022', lib: ['ES2022', 'DOM'], strict: true, noEmit: true, types: [] },
    }));
    writeFileSync(join(gui, 'src', 'planted.ts'), 'export const s = AbortSignal.any([]);\n');
    const { violations } = scanGui({ guiDir: gui, floorPath, toolchainDir: GUI_DIR });
    assert.deepEqual(violations.map(v => [v.file, v.api]), [['gui/src/planted.ts', 'AbortSignal.any']]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
