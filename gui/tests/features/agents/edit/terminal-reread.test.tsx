import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import { createAgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import { useAgentEditController } from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';

function answer(status: string): AgentCellGetResult {
  const cell = {
    cellId: 'c.1', revision: 4, members: [{ ref: 'lead', role: 'harness' }],
    params: { 'cell.members': { lead: { kind: 'claude' } } },
  };
  const terminal = { status, statusKind: 'permission', statusSinceMs: null, waitingForTurnEnd: false };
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
