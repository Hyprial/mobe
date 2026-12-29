import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, test, vi } from 'vitest';
import { checkDeferral } from './defer-probe.mjs';

test.each([
  ['ok', 'PASS', 'PASS'],
  ['stale', 'PASS', 'FAIL'],
  ['timeout', 'PASS', 'BLOCKED'],
  ['wrong', 'FAIL', 'BLOCKED'],
  ['absent', 'BLOCKED', 'BLOCKED'],
])('checks a fresh offer across a group message (%s)', async (mode, outcome, recovery) => {
  const root = await mkdtemp(join(tmpdir(), 'defer-'));
  const leave = vi.fn();
  const send = vi.fn();
  const controls = {
    leave,
    send,
    check: async (stage, version) => {
      expect(version).toBe(stage === 'first' ? '999.0.0' : '999.0.1');
      expect(await readFile(join(root, 'defer-offer'), 'utf8')).toBe(stage);
      if (mode === 'absent') return null;
      if (mode === 'timeout' && stage === 'second') throw Object.assign(new Error(), { name: 'TimeoutError' });
      if (mode !== 'stale' || stage === 'first') await writeFile(join(root, 'defer-' + stage), '');
      return mode !== 'wrong';
    },
  };
  try {
    await checkDeferral(root, controls);
    const report = JSON.parse(await readFile(join(root, 'defer.json'), 'utf8'));
    expect(report).toEqual({ action: mode === 'absent' ? 'FAIL' : 'PASS', outcome, recovery });
    expect(leave).toHaveBeenCalledTimes(['wrong', 'absent'].includes(mode) ? 0 : 1);
    expect(send).toHaveBeenCalledTimes(['wrong', 'absent'].includes(mode) ? 0 : 1);
    await expect(readFile(join(root, 'defer-offer'))).rejects.toMatchObject({ code: 'ENOENT' });
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
