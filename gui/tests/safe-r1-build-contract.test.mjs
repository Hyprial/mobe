/*
 * Decision record (GUI rework F, 2026-12-09; the line coordinator's ruling on the three gates that are red on the
 * base branch):
 * - `verify:safe-r1-build` guards one real property: the product closure of a production build carries no
 *   development marker, even when the development switches are set.
 * - It was red on the base branch because it read the whole output, including `dev-tools/`, the development tool
 *   layer that ships with the wheel on purpose (`mobe gui --with-dev-tools`) and is made of those markers.
 * - The check now reads the product closure only. These cases are its control: the same marker passes inside
 *   `dev-tools/` and fails in `assets/` or `index.html`. Without them a scan that read nothing would pass.
 */
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';
import { productionClosureProblems } from './safe-r1-build-contract.mjs';

const roots = [];

afterAll(async () => {
  await Promise.all(roots.map((root) => rm(root, { recursive: true, force: true })));
});

async function output(files) {
  const base = await mkdtemp(join(tmpdir(), 'gui-safe-r1-closure-'));
  roots.push(base);
  const dist = join(base, 'dist');
  for (const [name, content] of Object.entries({ 'index.html': '<!doctype html><title>mobe</title>', 'assets/main.js': 'console.log("mobe")', ...files })) {
    await mkdir(join(dist, name, '..'), { recursive: true });
    await writeFile(join(dist, name), content);
  }
  return dist;
}

const MARKER = 'dev-module-index';

describe('safe R1 build contract: the product closure', () => {
  it('accepts a development marker inside the tool layer that ships on purpose', async () => {
    expect(await productionClosureProblems(await output({ 'dev-tools/tools.js': `const a="${MARKER} dev-01";` }))).toEqual([]);
  });

  it('fails the same marker in a product asset', async () => {
    expect((await productionClosureProblems(await output({ 'assets/x.js': `const a="${MARKER}";`, 'dev-tools/tools.js': MARKER }))).join('\n')).toContain(MARKER);
  });

  it('fails the same marker in index.html', async () => {
    expect((await productionClosureProblems(await output({ 'index.html': `<div class="${MARKER}"></div>` }))).join('\n')).toContain(MARKER);
  });

  it('still fails the preview copy and the synthetic seeds it always listed, wherever they are in the closure', async () => {
    expect((await productionClosureProblems(await output({ 'assets/x.css': '.a::after{content:"本地测试数据"}' }))).join('\n')).toContain('本地测试数据');
    expect((await productionClosureProblems(await output({ 'assets/x.js': 'const host="studio-mac";' }))).join('\n')).toContain('studio-mac');
  });

  it('reads a product file at the top level next to index.html', async () => {
    expect((await productionClosureProblems(await output({ 'sw.js': `const a="${MARKER}";` }))).join('\n')).toContain(MARKER);
  });
});
