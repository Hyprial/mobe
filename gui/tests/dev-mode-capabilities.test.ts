/**
 * Decision record (GUI rework P1 layer G, 2026-12-09): the agent-chat mock adapter is deleted with the old chat page, so
 * its unknown/failure case and its scoped-file entry go; send recovery is asserted on the chat-channels send API.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
describe('WP3 scope carries no build-mode product branches', () => {
  const scopedFiles = [
    '../src/dev/session/session-types.ts',
    '../src/dev/session/initial-session.ts',
    '../src/dev/session/session-reducer.ts',
    '../src/dev/session/session-selectors.ts',
    '../src/dev/session/linked-gateways.ts',
    '../src/dev/chat-scenarios.ts',
    '../src/dev/j2-scenarios.ts',
    '../src/dev/remaining-scenarios.ts',
    '../src/dev/fixtures/demo.ts',
  ];

  it.each(scopedFiles)('%s has no build-mode product branch', (relative) => {
    const source = readFileSync(new URL(relative, import.meta.url), 'utf8');
    expect(source).not.toMatch(/import\.meta\.env\.DEV|__MOBE_DEV_/);
  });

});
