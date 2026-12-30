import { createTestAgentsApi as createAgentsApi } from '../../../unified-backend/agents-test-client';
import { renderHook, waitFor } from '@testing-library/react';
import { agentDirectoryOf, useAgentDirectory, type AgentsApi } from '../../../../src/features/agents';
import { describe, expect, it, vi } from 'vitest';

import { AGENTS_LIST_ROWS_DATA } from '../../../fixtures/agents/agent-list';

describe('agents directory (read-side wiring)', () => {
  it.each([false, true])('tracks the first completed read until the last subscriber leaves (failed: %s)', async failed => {
    const list = vi.fn().mockResolvedValue([]);
    if (failed) list.mockRejectedValueOnce(new Error('initial read failed'));
    const store = agentDirectoryOf({ list } as AgentsApi)!;
    const leaveFirst = store.subscribe(vi.fn(), 2000);
    const leaveLast = store.subscribe(vi.fn(), 2000);
    expect(store.getSnapshot()).toMatchObject({ status: 'loading', hasCompletedRead: false });
    await store.refresh();
    expect(store.getSnapshot()).toMatchObject({ status: failed ? 'error' : 'ready', hasCompletedRead: true });
    leaveFirst();
    expect(store.getSnapshot().hasCompletedRead).toBe(true);
    leaveLast();
    const reads = list.mock.calls.length;
    store.reload();
    expect(list).toHaveBeenCalledTimes(reads);
    expect(store.getSnapshot()).toEqual({ status: 'loading', hasCompletedRead: false, rows: [] });

    const leaveNew = store.subscribe(vi.fn(), 2000);
    expect(store.getSnapshot()).toMatchObject({ status: 'loading', hasCompletedRead: false });
    await store.refresh();
    expect(store.getSnapshot()).toMatchObject({ status: 'ready', hasCompletedRead: true });
    leaveNew();
  });

  it.each([false, true])('ignores a read that predates a reload until the new result arrives (failed: %s)', async failed => {
    let finishOld!: () => void;
    let finishFresh!: () => void;
    const old = new Promise<never[]>((resolve, reject) => {
      finishOld = () => failed ? reject(new Error('obsolete read')) : resolve([]);
    });
    const fresh = new Promise<never[]>(resolve => { finishFresh = () => resolve([]); });
    const list = vi.fn().mockResolvedValueOnce([{ actor: 'before' }])
      .mockReturnValueOnce(old).mockReturnValueOnce(fresh);
    const store = agentDirectoryOf({ list } as AgentsApi)!;
    const leave = store.subscribe(vi.fn(), 60000);
    try {
      await store.refresh();
      const pending = store.refresh();
      store.reload();
      store.reload();
      finishOld();
      await pending;
      expect(list).toHaveBeenCalledTimes(3);
      expect(store.getSnapshot()).toMatchObject({ status: 'loading', rows: [{ actor: 'before' }] });
      expect(store.getSnapshot().error).toBeUndefined();
      finishFresh();
      await store.refresh();
      expect(store.getSnapshot()).toMatchObject({ status: 'ready', rows: [] });
      expect(list).toHaveBeenCalledTimes(3);
    } finally {
      leave();
    }
  });

  it('rejects a superseded follow-up and reports the final read failure', async () => {
    let finishFirst!: () => void;
    let finishSecond!: () => void;
    let failLast!: () => void;
    const first = new Promise<never[]>(resolve => { finishFirst = () => resolve([]); });
    const second = new Promise<never[]>(resolve => { finishSecond = () => resolve([]); });
    const last = new Promise<never[]>((_, reject) => { failLast = () => reject(new Error('final read failed')); });
    const rows = [{ actor: 'before' }];
    const list = vi.fn().mockResolvedValueOnce(rows)
      .mockReturnValueOnce(first).mockReturnValueOnce(second).mockReturnValueOnce(last);
    const store = agentDirectoryOf({ list } as AgentsApi)!;
    const leave = store.subscribe(vi.fn(), 60000);
    try {
      await store.refresh();
      const initial = store.refresh();
      store.reload();
      finishFirst();
      await initial;
      expect(list).toHaveBeenCalledTimes(3);
      const followUp = store.refresh();
      store.reload();
      store.reload();
      finishSecond();
      await followUp;
      expect(list).toHaveBeenCalledTimes(4);
      expect(store.getSnapshot()).toMatchObject({ status: 'loading', rows });
      failLast();
      await store.refresh();
      expect(store.getSnapshot()).toMatchObject({ status: 'error', rows, error: 'final read failed' });
      expect(list).toHaveBeenCalledTimes(4);
    } finally {
      leave();
    }
  });

  it('updates observed runtime without navigation and stops reads on unmount', async () => {
    const api = createAgentsApi({
      async request(method) {
        if (method !== 'agent.list') throw new Error(`unexpected method ${method}`);
        return { ok: true, agents: AGENTS_LIST_ROWS_DATA, agentsWithoutRoutine: [] };
      },
    });
    const initial = await api.list!();
    const list = vi.spyOn(api, 'list').mockResolvedValueOnce(initial).mockResolvedValue([]);
    const { result, unmount } = renderHook(() => useAgentDirectory(api));
    await waitFor(() => expect(result.current.rows).toHaveLength(initial.length));
    await waitFor(() => expect(result.current.rows).toEqual([]), { timeout: 5000 });
    expect(result.current.status).toBe('ready');
    unmount();
    const count = list.mock.calls.length;
    await new Promise(resolve => setTimeout(resolve, 2200));
    expect(list).toHaveBeenCalledTimes(count);
  }, 10000);
});
