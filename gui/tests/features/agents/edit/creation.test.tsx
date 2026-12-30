import { act, renderHook } from '@testing-library/react';
import { connectContractMock } from '../../../../src/dev/contract-mock';
import { AgentRequestError } from '../../../../src/features/agents/impl/api/agent-writes';
import { createAgentDraftStore, type AgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import { useAgentEditController, type AgentEditPorts } from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';

function harness({ ports, drafts = createAgentDraftStore() }: { ports: AgentEditPorts; drafts?: AgentDraftStore }) {
  const shell = { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() };
  const hook = renderHook(() => useAgentEditController({
    ports, drafts, shell, mode: { kind: 'create' }, ownerName: 'alice', avatar: { look: null, image: null },
  }));
  return { ...hook, shell, drafts };
}

describe('creation receipts', () => {
  it('does not turn a dispatched timeout into a definite rejection', async () => {
    const create = vi.fn().mockRejectedValue(new AgentRequestError('DOMAIN_COMMAND_TIMEOUT', 'late', 'dispatched'));
    const { result } = harness({ ports: { create } });
    act(() => result.current.actions.onName?.('Ops'));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(result.current.model.publish.state).toBe('unknown');
    expect(create).toHaveBeenCalledOnce();
  });

  it('does not overwrite a newer draft when a previous request finally resolves', async () => {
    let finish!: () => void;
    const create = vi.fn(() => new Promise<{ agentId: string; actor: string }>(resolve => {
      finish = () => resolve({ agentId: 'a.first', actor: 'first' });
    }));
    const first = harness({ ports: { create } });
    act(() => first.result.current.actions.onName?.('first'));
    act(() => first.result.current.actions.onCreate?.());
    first.unmount();
    const second = harness({ ports: { create }, drafts: first.drafts });
    act(() => second.result.current.actions.onName?.('second'));
    await act(async () => { finish(); });
    expect(first.drafts.get('create')?.displayName).toBe('second');
    expect(first.shell.navigate).not.toHaveBeenCalled();
  });

  it.each(['unique', 'ambiguous', 'missing', 'replaced'])('checks a legacy receipt before editing a %s directory match', async kind => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const [agent] = await createAgentPorts(connection).edit.list!();
    const row = { ...agent, agentId: 'a.local' };
    const rows = kind === 'missing' ? [] : kind === 'ambiguous' ? [row, { ...row, agentId: 'a.other' }]
      : kind === 'replaced' ? [{ ...row, createdAtMs: 1 }] : [row];
    const list = vi.fn(async () => rows);
    const create = vi.fn(async () => ({
      actor: row.actor, created: true, uri: row.uri, createdAtMs: row.createdAtMs,
      orgMembership: { state: 'pending' as const, org: 'team' },
    }));
    const { result, shell, drafts } = harness({ ports: { create, list } });
    act(() => result.current.actions.onName?.(row.actor));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(list).toHaveBeenCalledOnce();
    expect(create).toHaveBeenCalledOnce();
    if (kind === 'unique') {
      expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: row.agentId, focusTitle: true });
      expect(drafts.creation?.problems.join('')).toContain('组织关联结果未知');
    } else {
      expect(shell.navigate).not.toHaveBeenCalled();
      expect(result.current.unconfirmed).toContain('已创建');
      expect(result.current.actions.onCreate).toBeUndefined();
    }
  });
});
