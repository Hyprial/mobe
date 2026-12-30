// @vitest-environment node
import { execFileSync } from 'node:child_process';
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, it } from 'vitest';

const doc = JSON.parse(readFileSync(new URL('../../../../../contract/e2e/product-cases.json', import.meta.url)));
const inventory = doc.groups.flatMap(group => group.sections.flatMap(section => section.cases));
export function checkJourneys(cases) {
  for (const [id, [script, ...checks]] of Object.entries(cases)) {
    it(`registers ${id} and its independent evidence`, () => {
      const row = inventory.find(c => c.id === id);
      expect(row.test).toBe(`gui/tests/acceptance/product/${script}.mjs`);
      expect(row.also).toEqual(checks);
    });
  }

  for (const script of new Set(Object.values(cases).map(([script]) => script))) {
    it(`runs ${script} and reports all unavailable checks without leaking user data`, () => {
      const selected = Object.entries(cases).filter(([, [file]]) => file === script);
      const request = { token: 'nonce', sha: 'a'.repeat(40), batch: 'local', cases: Object.fromEntries(
        selected.map(([id, [, ...also]]) => [id, ['action', 'outcome', 'recovery', ...also]])) };
      const root = mkdtempSync(join(tmpdir(), 'product-test-'));
      const output = join(root, 'report.json');
      try {
        const file = fileURLToPath(new URL('../' + script + '.mjs', import.meta.url));
        const stdout = execFileSync(process.execPath, [file], {
          timeout: 15_000, encoding: 'utf8',
          env: { HOME: root, PATH: process.env.PATH, MOBE_PRODUCT_REQUEST: JSON.stringify(request),
            MOBE_PRODUCT_RESULTS: output },
        });
        expect(stdout).toBe('');
        expect(JSON.parse(readFileSync(output, 'utf8'))).toEqual({
          token: request.token, sha: request.sha, batch: request.batch,
          results: Object.fromEntries(selected.map(([id]) =>
            [id, Object.fromEntries(request.cases[id].map(key => [key, 'BLOCKED']))])),
        });
      } finally {
        rmSync(root, { recursive: true, force: true });
      }
    }, 20_000);
  }

}
