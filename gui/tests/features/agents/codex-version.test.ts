/**
 * A terminal Codex that is too old is named after a start and after a failed one (#2930). The sentence is read from the
 * Python source, so that a change of its form on either side fails here.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, it, vi } from 'vitest';

import { AgentRequestError, startFailureMessage } from '../../../src/features/agents/impl/api/agent-writes';
import { codexVersionText } from '../../../src/features/agents/impl/api/codex-version';
import { notifyStartWarnings } from '../../../src/features/agents/impl/launch/start-warnings';

const source = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)),
  '../../../../src/mobe/core/edge/adapters/harness/codex/interface/version.py'), 'utf8');
const oldest = source.match(/^OLDEST_CODEX_VERSION = "([\d.]+)"$/m)![1];
const template = [...source.match(/^OLD_CODEX_TEXT = \(\n([\s\S]*?)^\)/m)![1].matchAll(/^ {4}"([^"\\]*)"$/gm)]
  .map((line) => line[1]).join('');
const sentence = template.replace('{found}', '0.159.0').replace('{oldest}', oldest);
const text = `Codex 0.159.0 版本太旧，在终端里可能起不来，或者状态显示不准。请按原来的安装方式更新到 ${oldest} 或更新的版本，例如：npm install -g @openai/codex@latest`;

it('reads both versions and the command out of the sentence of the daemon', () => {
  expect(sentence).not.toMatch(/[{}]/);
  expect(codexVersionText(sentence)).toBe(text);
  expect(codexVersionText(sentence.replace('0.159.0', '0.164.0-rc.1'))).toBe(text.replace('0.159.0', '0.164.0-rc.1'));
  expect([null, undefined, 'exit 1', `${sentence} && more`].map(codexVersionText)).toEqual([null, null, null, null]);
});

it('tells the user after a start that worked, once and with the name of the Agent', () => {
  const notify = vi.fn();
  notifyStartWarnings(['other', sentence, sentence], 'worker', notify, 'user:a');
  expect(notify.mock.calls).toEqual([[{ tone: 'warning', text: `worker 用的 ${text}`, identity: 'user:a' }]]);
});

it('tells the user after a failed start, also when the result is unknown', () => {
  const failure = (dispatch: 'dispatched' | 'unknown', message: string) => startFailureMessage(new AgentRequestError(
    'DOMAIN_COMMAND_TIMEOUT', message, dispatch, null, true));
  for (const dispatch of ['dispatched', 'unknown'] as const) {
    const plain = failure(dispatch, 'harness start did not complete within 60s');
    expect(plain.text).not.toContain('Codex');
    expect(failure(dispatch, `harness start did not complete within 60s ${sentence}`))
      .toEqual({ ...plain, text: plain.text + text });
  }
});
