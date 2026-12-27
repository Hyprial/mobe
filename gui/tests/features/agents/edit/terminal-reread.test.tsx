import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import { createAgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import { useAgentEditController } from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';

function answer(status: string, waitingForTurnEnd = false): AgentCellGetResult {
  const cell = {
    cellId: 'c.1', revision: 4, members: [{ ref: 'lead', role: 'harness' }],
    params: { 'cell.members': { lead: { kind: 'claude' } } },
  };
  const terminal = { status, statusKind: 'permission', statusSinceMs: null, waitingForTurnEnd };
  const snapshot = { members: [{ name: 'lead', role: 'harness', phase: 'ready', running: true, lastError: null, terminal }] };
  return { ok: true, cell, snapshot } as never;
}

describe('the terminal is read again when a member is opened', () => {
  it.each([
    ['the wait ended', 'blocked', 'working', undefined],
    ['a wait began', 'working', 'blocked', '等你确认权限'],
  ])('%s', async (_case, before, after, text) => {
    let finish!: (value: AgentCellGetResult) => void;
    const cellGet = vi.fn().mockResolvedValueOnce(answer(before))
      .mockImplementationOnce(() => new Promise<AgentCellGetResult>((resolve) => { finish = resolve; }))
      .mockRejectedValue(new Error('unreachable'));
    const input = {
      mode: { kind: 'edit' as const, agentId: 'a.lead' }, drafts: createAgentDraftStore(), ownerName: 'alice',
      shell: { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() }, avatar: { look: null, image: null },
      ports: { cellGet, cellUpdate: vi.fn() },
    };
    const { result } = renderHook(() => useAgentEditController(input));
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    const waiting = () => result.current.model.members.harness[0]?.waiting;

    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    expect(cellGet).toHaveBeenCalledTimes(2);
    expect(waiting()).toBeUndefined();
    await act(async () => { finish(answer(after)); });
    expect(waiting()).toBe(text);

    act(() => result.current.actions.onCloseEditor());
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    expect(cellGet).toHaveBeenCalledTimes(3);
    expect(waiting()).toBeUndefined();
  });
});

describe('new settings that wait for the end of the turn', () => {
  afterEach(() => { vi.useRealTimers(); });

  it('is not read again for a member that never ran', async () => {
    vi.useFakeTimers();
    const never = answer('idle');
    Object.assign((never as unknown as { snapshot: { members: object[] } }).snapshot.members[0]!,
      { phase: 'missing', running: false, terminal: undefined });
    const cellGet = vi.fn().mockResolvedValue(never);
    const { result } = renderHook(() => useAgentEditController({
      mode: { kind: 'edit' as const, agentId: 'a.lead' }, drafts: createAgentDraftStore(), ownerName: 'alice',
      shell: { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() }, avatar: { look: null, image: null },
      ports: { cellGet, cellUpdate: vi.fn() },
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.model.status).toBe('ready');
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(cellGet).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['the program restarted', () => Promise.resolve(answer('idle'))],
    ['the read failed', () => Promise.reject(new Error('unreachable'))],
  ])('are read again without any other signal until %s', async (_case, last) => {
    vi.useFakeTimers();
    const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    const cellGet = vi.fn().mockResolvedValueOnce(answer('working', true)).mockResolvedValueOnce(answer('working', true))
      .mockImplementation(last);
    const input = {
      mode: { kind: 'edit' as const, agentId: 'a.lead' }, drafts: createAgentDraftStore(), ownerName: 'alice',
      shell: { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() }, avatar: { look: null, image: null },
      ports: { cellGet, cellUpdate: vi.fn() },
    };
    const { result } = renderHook(() => useAgentEditController(input));
    const waiting = () => result.current.model.members.harness[0]?.waiting;
    const text = '新设置在这一轮结束后生效，到时程序会重新启动';
    await pass(0);
    expect(cellGet).toHaveBeenCalledTimes(1);
    expect(waiting()).toBe(text);

    await pass(5000);
    expect(cellGet).toHaveBeenCalledTimes(2);
    expect(waiting()).toBe(text);

    await pass(5000);
    expect(cellGet).toHaveBeenCalledTimes(3);
    expect(waiting()).toBeUndefined();

    await pass(20000);
    expect(cellGet).toHaveBeenCalledTimes(3);
  });
});
