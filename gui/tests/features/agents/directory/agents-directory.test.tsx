import { createTestAgentsApi as createAgentsApi } from '../../../unified-backend/agents-test-client';
import { renderHook, waitFor } from '@testing-library/react';
import { useAgentDirectory } from '../../../../src/features/agents/impl/api/use-agent-directory';
import { describe, expect, it } from 'vitest';

import { AGENTS_LIST_ROWS_DATA } from '../../../fixtures/agents/agent-list';

describe('agents directory (read-side wiring)', () => {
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
