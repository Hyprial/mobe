import { createTestAgentsApi as createAgentsApi } from '../../../unified-backend/agents-test-client';
import { render, renderHook, screen, waitFor } from '@testing-library/react';
import { useAgentDirectory } from '../../../../src/features/agents/impl/api/use-agent-directory';
import { describe, expect, it } from 'vitest';

import { AgentList } from '../../../../src/features/agents/impl/AgentList';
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

describe('create entry availability', () => {
  const baseProps = {
    agents: [], query: '', filter: 'all' as const,
    ownerFilter: 'all', hostFilter: 'all', ownerOptions: [], hostOptions: [],
    onOwnerFilter: () => {}, onHostFilter: () => {}, onCreate: () => {},
    onOpen: () => {}, onQuery: () => {}, onFilter: () => {}, onClearFilters: () => {},
  };

  it('renders no create control when the list has no way to create, and no explanation either', () => {
    render(<AgentList {...baseProps} total={3} onCreate={undefined} />);
    expect(screen.queryByRole('button', { name: /创建 Agent/ })).toBeNull();
    expect(document.body.textContent).not.toMatch(/暂不可用|尚未开放/);
  });

  it('renders an enabled create entry without title or alternate name when it can create', () => {
    render(<AgentList {...baseProps} total={3} />);
    const create = screen.getByRole('button', { name: '创建 Agent' });
    expect(create).toBeEnabled();
    expect(create).not.toHaveAttribute('title');
    expect(create).not.toHaveAttribute('aria-label');
  });

  it('keeps the create entry for an empty organization and points at it', () => {
    render(<AgentList {...baseProps} total={0} />);
    expect(screen.getByRole('button', { name: '创建 Agent' })).toBeEnabled();
    expect(screen.getByText('还没有 Agent。使用上方“创建 Agent”开始。')).toBeInTheDocument();
  });

  it('an empty list without a create entry does not point at one', () => {
    render(<AgentList {...baseProps} total={0} onCreate={undefined} />);
    expect(screen.queryByRole('button', { name: /创建 Agent/ })).toBeNull();
    expect(screen.getByText('还没有 Agent。')).toBeInTheDocument();
  });
});

 it('does not add a clear action for a runtime filter, including an empty result', () => {
  render(<AgentList agents={[]} total={1} query="" filter="available" availabilityMode="runtime"
    ownerFilter="" hostFilter="" ownerOptions={[]} hostOptions={[]}
    onOwnerFilter={() => {}} onHostFilter={() => {}} onCreate={() => {}} onOpen={() => {}}
    onQuery={() => {}} onFilter={() => {}} onClearFilters={() => {}} />);
  expect(screen.getByRole('button', { name: '全部' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '清除筛选' })).toBeNull();
});
