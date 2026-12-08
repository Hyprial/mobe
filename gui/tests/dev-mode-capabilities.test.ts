import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
describe('fixture source label ownership', () => {
  it('the adapter keeps unknown and failure semantics for every scenario', async () => {
    const { createAgentChatMock } = await import('../src/dev/mock/agent-chat');
    await expect(
      createAgentChatMock('unknown').call('sessions.send', {
        sessionId: 'fixture-session',
        request: { text: '查询', idempotencyKey: 'lost-key' },
      }),
    ).rejects.toThrow();
    await expect(
      createAgentChatMock('failure').call('sessions.send', {
        sessionId: 'fixture-session',
        request: { text: '查询', idempotencyKey: 'fail-key' },
      }),
    ).rejects.toThrow();
  });
});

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
    '../src/dev/mock/agent-chat.ts',
  ];

  it.each(scopedFiles)('%s has no build-mode product branch', (relative) => {
    const source = readFileSync(new URL(relative, import.meta.url), 'utf8');
    expect(source).not.toMatch(/import\.meta\.env\.DEV|__MOBE_DEV_/);
  });

});
