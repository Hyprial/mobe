import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'vitest';
import { checkChannel } from './channel-probe.mjs';

async function run(outcome) {
  const root = await mkdtemp(join(tmpdir(), 'channel-test-'));
  const report = async () => JSON.parse(await readFile(join(root, 'channels.json'), 'utf8'));
  const beforeSave = [];
  let opened = 0;
  function screen(track) {
    const saved = {
      or() { return this; },
      first() { return this; },
      last() { return this; },
      async waitFor() {
        if (outcome === 'timeout') throw Object.assign(new Error('no response'), { name: 'TimeoutError' });
      },
    };
    return {
      page: {
        locator: () => saved,
        getByText: text => ({
          isVisible: async () => outcome === 'rejected' && text === '更新设置保存失败',
        }),
        getByRole(role, { name }) {
          if (role === 'button' && name === '检查更新') return { isVisible: async () => false };
          if (role === 'option') return { click: async () => beforeSave.push(await report()) };
          if (role === 'region') return { getByText: () => saved };
          throw new Error('unexpected control');
        },
        close: async () => {},
      },
      field: { click: async () => {}, getAttribute: async () => track },
    };
  }
  try {
    await checkChannel(root, screen('stable'), async () => {
      opened += 1;
      return screen(opened === 1 && outcome !== 'mismatch' ? 'internal' : 'stable');
    });
    return { saved: await report(), beforeSave, opened };
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

test.each([
  ['rejected', 'FAIL', 0],
  ['mismatch', 'FAIL', 1],
  ['timeout', 'BLOCKED', 0],
  ['restored', 'PASS', 2],
])('channel switch %s preserves the separate update result', async (outcome, expected, count) => {
  const { saved, beforeSave, opened } = await run(outcome);
  const initial = { action: 'FAIL', outcome: 'BLOCKED', recovery: 'BLOCKED', '57.6': 'BLOCKED' };
  assert.deepEqual(beforeSave[0], initial);
  assert.deepEqual(saved, { ...initial, '57.6': expected });
  assert.equal(opened, count);
});
