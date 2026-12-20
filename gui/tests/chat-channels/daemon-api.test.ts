import { createGeneratedClient } from '../../src/client/generated';
import { createChatChannelsDaemonApi } from '../../src/features/chat-channels';

it('uses one injected client for chat reads', async () => {
  const calls: string[] = [];
  const client = createGeneratedClient({ invoke: async <T>(method: string): Promise<T> => {
    calls.push(method);
    return { ok: true, conversationId: 'c.conv-1', entries: [], nextCursor: null } as T;
  } });
  const api = createChatChannelsDaemonApi(client);
  expect(await api.messageRead.history('c.conv-1')).toEqual({ entries: [], nextCursor: null });
  expect(calls).toEqual(['conversations.history']);
});

it('allows time for verified member admission and never retries message.send', async () => {
  const failure = new Error('receipt missing');
  const invoke = vi.fn(async () => { throw failure; });
  const client = createGeneratedClient({ invoke });
  const params = {
    to: ['user:u.00000000-0000-4000-8000-000000000002'],
    message: 'hello', summary: 'hello', idempotencyKey: 'k'.repeat(43),
  };
  await expect(client.message.send(params)).rejects.toBe(failure);
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(invoke).toHaveBeenCalledWith('message.send', params, { budgetMs: 100_000, retry: 'never' });
});

it('keeps backend failures visible without a local success fallback', async () => {
  const failure = new Error('backend unavailable');
  const client = createGeneratedClient({ invoke: async <T>(): Promise<T> => { throw failure; } });
  const api = createChatChannelsDaemonApi(client);
  await expect(api.messageRead.history('c.conv-1')).rejects.toBe(failure);
});
