/**
 * An unsupported Pi version is named wherever a failed start is shown. The daemon's test
 * (tests/daemon/harnesses/pi/connections/test_launch.py) checks that SENTENCE is the text the daemon sends.
 */
import { expect, it } from 'vitest';

import { AgentRequestError, startFailureMessage } from '../../../src/features/agents/impl/api/agent-writes';
import { piVersionText } from '../../../src/features/agents/impl/api/pi-version';

const SENTENCE = 'Unsupported Pi version. A Pi Agent with a bound model needs Pi 0.85.1, 1.2.0, 1.3.0 or 1.11.0. Run: npm install -g @earendil-works/pi-coding-agent@1.11.0';
const TEXT = '本机的 Pi 版本不受支持，启动未完成。绑了模型的 Pi Agent 支持 Pi 0.85.1、1.2.0、1.3.0、1.11.0，请安装 1.11.0：npm install -g @earendil-works/pi-coding-agent@1.11.0';

it('a refused start names the supported versions and the install command', () => {
  const text = (message: string, data: object | null = null) => startFailureMessage(
    new AgentRequestError('MODEL_COMBINATION_UNSUPPORTED', message, 'dispatched', data, true)).text;
  expect(text(`harness.ensure failed: MODEL_COMBINATION_UNSUPPORTED: ${SENTENCE}`,
    { phase: 'admission', reason: 'sdk-version' })).toBe(TEXT);
  expect(startFailureMessage(new AgentRequestError(
    'HARNESS_START_FAILED', 'pi could not start', 'dispatched', { lastError: SENTENCE }, true)).text).toBe(TEXT);
  expect(text('MODEL_COMBINATION_UNSUPPORTED: admission/runtime-option')).toMatch(/组合不受支持/);
  expect(startFailureMessage(new AgentRequestError(
    'MODEL_COMBINATION_UNSUPPORTED', SENTENCE, 'unknown', null, true)).text).toContain('结果未知');
});

it('a failure saved by an earlier daemon still names the Pi version', () => {
  expect(piVersionText('harness.ensure failed: MODEL_COMBINATION_UNSUPPORTED: MODEL_COMBINATION_UNSUPPORTED: admission/sdk-version'))
    .toMatch(/^本机的 Pi 版本不受支持.*重新启动/);
});

it('leaves every other reason to the caller', () => {
  expect(piVersionText(null, undefined, 'exit 1', 'Unsupported Pi version.', `${SENTENCE} && more`)).toBeNull();
});
