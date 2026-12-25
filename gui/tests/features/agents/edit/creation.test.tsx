import { act, renderHook } from '@testing-library/react';
import { connectContractMock } from '../../../../src/dev/contract-mock';
import { AgentRequestError } from '../../../../src/features/agents/impl/api/agent-writes';
import type { HarnessModelPorts } from '../../../../src/features/agents/impl/api/model-binding';
import { draftFromCell, type CellDocument } from '../../../../src/features/agents/impl/edit/cell-draft';
import { createAgentDraftStore, type AgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import { useAgentEditController, type AgentEditPorts } from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';

const NOT_WOKEN = 'This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: '
  + 'type in the terminal. To receive messages automatically, run it in the background.';
const notWokenNotice = (name: string) => ({
  tone: 'warning', text: name + ' 在终端里用 Magpie 模型，新消息不会自动叫醒它，需要在终端里输入；要自动收消息，请用后台方式。',
});

function harness({ ports, modelPorts, drafts = createAgentDraftStore() }: {
  ports: AgentEditPorts; modelPorts?: HarnessModelPorts; drafts?: AgentDraftStore;
}) {
  const shell = { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() };
  const hook = renderHook(() => useAgentEditController({
    ports, modelPorts, drafts, shell, sessionIdentity: 'user-a', mode: { kind: 'create' }, ownerName: 'alice', avatar: { look: null, image: null },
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

describe('start warnings after creation (#2874)', () => {
  const cell = {
    cellId: 'c.1', revision: 1, members: [{ ref: 'lead', role: 'harness' }],
    params: { 'cell.members': { lead: { kind: 'claude' } } },
  } as CellDocument;
  const createAndStart = async (warnings: readonly string[], leaveBeforeAnswer = false) => {
    const drafts = createAgentDraftStore();
    drafts.set('create', {
      base: null, draft: draftFromCell(cell), displayName: '研究助手', cwd: '', startAfterCreate: true, tab: 'basics',
    });
    const { result, shell, unmount } = harness({ drafts, ports: {
      create: async () => ({ agentId: 'a.builder', actor: 'builder' }),
      cellGet: async () => ({ ok: true, cell, snapshot: null }) as Awaited<ReturnType<NonNullable<AgentEditPorts['cellGet']>>>,
      cellUpdate: vi.fn().mockResolvedValue({ revision: 2 }),
      start: async () => {
        if (leaveBeforeAnswer) unmount();
        return { accepted: true, running: true, warnings };
      },
    }, modelPorts: { readMember: async () => ({
      agentId: 'a.builder', member: 'lead', binding: null, operation: null, cleanupPending: false,
      cell: { revision: 2, intentMatches: null },
    }) } as HarnessModelPorts });
    await act(async () => { result.current.actions.onCreate?.(); });
    if (!leaveBeforeAnswer) expect(drafts.creation).toMatchObject({ launch: '启动成功，运行中。', problems: [] });
    return shell;
  };

  it('says once that new messages do not wake the new Agent', async () => {
    const shell = await createAndStart(['other warning', NOT_WOKEN]);
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith({ ...notWokenNotice('研究助手'), identity: 'user-a' });
  });

  it('names the new Agent when the page is left before the answer', async () => {
    const shell = await createAndStart([NOT_WOKEN], true);
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith({ ...notWokenNotice('研究助手'), identity: 'user-a' });
    expect(shell.navigate).not.toHaveBeenCalled();
  });

  it.each([[[]], [['other warning']]])('shows only the usual result for %o', async (warnings) => {
    const shell = await createAndStart(warnings);
    expect(shell.notify).not.toHaveBeenCalled();
  });
});
