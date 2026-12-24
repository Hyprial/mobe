/**
 * The GUI recognises one start warning by its exact English text (#2874). This binds that text to the daemon constant,
 * so that a change on either side fails here; it reads the Python source like tests/app/mobile-boundary.test.tsx does.
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { CLAUDE_NOT_WOKEN_NOTICE, notifyStartWarnings } from '../../../src/features/agents/impl/launch/start-warnings';

const DAEMON = fileURLToPath(new URL(
  '../../../../src/mobe/core/app/application/actors/agent_start/orchestrator.py', import.meta.url,
));

describe('start warnings', () => {
  it('matches the text the daemon sends, character for character', () => {
    const body = readFileSync(DAEMON, 'utf8').match(/^CLAUDE_NOT_WOKEN_NOTICE = \(\n([\s\S]*?)^\)/m)?.[1];
    const parts = [...(body ?? '').matchAll(/^ {4}"([^"\\]*)"$/gm)].map((line) => line[1]);
    expect(parts.length).toBeGreaterThan(0);
    expect(parts.join('')).toBe(CLAUDE_NOT_WOKEN_NOTICE);
  });

  it('says a repeated warning once and leaves a similar one alone', () => {
    const notify = vi.fn();
    notifyStartWarnings([CLAUDE_NOT_WOKEN_NOTICE, CLAUDE_NOT_WOKEN_NOTICE], notify);
    expect(notify).toHaveBeenCalledTimes(1);
    notifyStartWarnings([CLAUDE_NOT_WOKEN_NOTICE + ' More.', 'other'], notify);
    notifyStartWarnings(undefined, notify);
    expect(notify).toHaveBeenCalledTimes(1);
  });
});
