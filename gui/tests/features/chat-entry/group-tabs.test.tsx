import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createConnectedGuiCapabilities } from '../../../src/app/capabilities';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock/index.ts';
import { useGroupTabs } from '../../../src/features/chat/impl/controller/group-tabs';
import { createConversationPorts } from '../../../src/features/chat/impl/ports';

const root = (contractExamples('conversations.get').find(c => c.kind === 'success')!.params as { conversationId: string }).conversationId;
const input = contractExamples('conversations.group.create').find(c => c.kind === 'success')!.params as { title: string };

async function setup(cases: Record<string, string> = {}) {
  const { connection } = await connectContractMock({ scenario: 'success', cases });
  const capabilities = createConnectedGuiCapabilities(connection);
  const navigate = vi.fn();
  const refresh = vi.fn(async () => {});
  const hook = renderHook(({ current, caps }) => useGroupTabs(caps, current, navigate, refresh), {
    initialProps: { current: root as string | null, caps: capabilities },
  });
  await waitFor(() => expect(hook.result.current.busy).toBe(false));
  return { ...hook, connection, capabilities, navigate, refresh };
}

describe('group conversations', () => {
  it('uses only the selected root roster and listed conversation IDs', async () => {
    const { result, navigate } = await setup();
    const [first, second] = result.current.items!;
    expect(first.conversationId).toBe(root);
    result.current.onSelect!('unknown');
    expect(navigate).not.toHaveBeenCalled();
    result.current.onSelect!(second.conversationId);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: second.conversationId });
  });

  it('submits once and verifies the created association before navigating', async () => {
    const { result, connection, navigate, refresh } = await setup();
    const create = vi.spyOn(connection.client.conversations.group, 'create');
    const list = vi.spyOn(connection.client.conversations.group, 'list');
    const submit = result.current.onCreate!;
    const child = result.current.items![1].conversationId;
    await act(async () => {
      expect(await submit('   ')).toBe(false);
      expect(await Promise.all([submit(input.title), submit(input.title)])).toEqual([true, false]);
    });
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0][0]).toEqual({ groupId: root, title: input.title, idempotencyKey: expect.any(String) });
    expect(list).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: child });
  });

  it('keeps a mismatched creation receipt unconfirmed', async () => {
    const { result, navigate } = await setup();
    await act(async () => { expect(await result.current.onCreate!('another title')).toBe(false); });
    expect(navigate).not.toHaveBeenCalled();
    expect(result.current.error).toBeTruthy();
  });

  it('never navigates with stale callbacks or a refused capability', async () => {
    const { result, rerender, capabilities, navigate, connection } = await setup();
    const select = result.current.onSelect!;
    const submit = result.current.onCreate!;
    const create = vi.spyOn(connection.client.conversations.group, 'create');
    rerender({ current: null, caps: capabilities });
    select(root);
    expect(await submit(input.title)).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    rerender({ current: root, caps: { ...capabilities, methodAccess: undefined } });
    expect(result.current.onCreate).toBeUndefined();
    expect(result.current.onSelect).toBeUndefined();
  });

  it('does not publish a partial list or accept a refused read', async () => {
    const { result } = await setup({ 'conversations.group.list': 'unknown-group' });
    expect(result.current.error).toBeTruthy();
    expect(result.current.onCreate).toBeUndefined();
    expect(result.current.onRefresh).toBeTypeOf('function');
  });

  it('keeps direct heads out of group-only unread batches', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const list = vi.spyOn(connection.client.conversations.unread, 'list');
    const ports = createConversationPorts(connection);
    await ports.unread!(['c.' + 'a'.repeat(26), root]);
    expect(list).toHaveBeenCalledWith({ conversationIds: [root] });
  });
});

it('does not offer a read marker for direct conversations on the group-only surface', async () => {
  const { useReadMarker } = await import('../../../src/features/chat/impl/controller/use-read-marker');
  const { connection } = await connectContractMock({ scenario: 'success' });
  const ports = createConversationPorts(connection);
  const direct = renderHook(() => useReadMarker(ports, 'c.' + 'a'.repeat(26), 'message', vi.fn()));
  expect(direct.result.current).toBeUndefined();
  const group = renderHook(() => useReadMarker(ports, root, 'message', vi.fn()));
  expect(group.result.current).toBeTypeOf('function');
});

it('marks only the visible group and keeps read progress independent across accounts', async () => {
  const { useReadMarker } = await import('../../../src/features/chat/impl/controller/use-read-marker');
  const { result } = await setup();
  const sibling = result.current.items![1].conversationId;
  const account = () => ({
    groupReadStateOnly: true,
    markRead: vi.fn(async (conversationId: string, throughMessageId: string) => ({
      conversationId, lastReadMessageId: throughMessageId, unreadCount: 0,
    })),
  });
  const first = account();
  const second = account();
  const view = renderHook(({ ports, id }) => useReadMarker(ports, id, 'latest', vi.fn()), {
    initialProps: { ports: first, id: sibling },
  });
  view.rerender({ ports: first, id: root });
  expect(first.markRead).not.toHaveBeenCalled();
  await act(async () => { view.result.current!(); });
  view.rerender({ ports: second, id: root });
  expect(second.markRead).not.toHaveBeenCalled();
  await act(async () => { view.result.current!(); });
  expect(first.markRead.mock.calls).toEqual([[root, 'latest']]);
  expect(second.markRead.mock.calls).toEqual([[root, 'latest']]);
});
