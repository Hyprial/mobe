/**
 * GUI rework P2 layer 4 (2026-12-09; P2-plan §1.1, §1.5, §1.6, §5.1, owner decisions #9–#12): the edit page controller.
 * The round trip runs the real ports against the in-browser Contract Mock (load → edit → review → publish, the revision
 * conflict example, create). Fake ports cover what the examples cannot select: a second-step failure after create, an
 * unknown create or publish outcome, a user agent, the responsibility limit, a deleted agent and stored drafts.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import { agentsModule } from '../../../../src/app/routes/agents';
import { connectContractMock } from '../../../../src/dev/contract-mock/index';
import { AgentRequestError } from '../../../../src/features/agents/impl/api/agent-writes';
import { draftFromCell, setResponsibility, type CellDocument } from '../../../../src/features/agents/impl/edit/cell-draft';
import { createAgentDraftStore, type AgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import {
  useAgentEditController,
  type AgentEditControllerInput,
  type AgentEditPorts,
} from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';
import type { Selection } from '../../../../src/dev/contract-mock/index';

function fakeShell() {
  return { navigate: vi.fn(), toast: vi.fn(), notify: vi.fn() };
}

function cellAt(revision: number, extra: Partial<CellDocument['params']> = {}): CellDocument {
  return {
    cellId: 'c.1',
    revision,
    members: [{ ref: 'lead', role: 'harness' }],
    params: { 'cell.members': { lead: { kind: 'claude' } }, ...extra },
  };
}

function got(cell: CellDocument): AgentCellGetResult {
  return { ok: true, cell, snapshot: null } as AgentCellGetResult;
}

function harness(overrides: Partial<AgentEditControllerInput> & { readonly ports: AgentEditPorts | undefined }) {
  const shell = fakeShell();
  const drafts: AgentDraftStore = overrides.drafts ?? createAgentDraftStore();
  const input: AgentEditControllerInput = {
    mode: { kind: 'edit', agentId: 'a.lead' },
    drafts,
    shell,
    ownerName: 'alice',
    avatar: { look: null, image: null },
    ...overrides,
  };
  const view = renderHook((props: AgentEditControllerInput) => useAgentEditController(props), { initialProps: input });
  return { ...view, shell, drafts, input };
}

async function mockPorts(selection: Selection) {
  const bootstrap = await connectContractMock(selection);
  return createAgentPorts(bootstrap.connection);
}

describe('edit controller against the Contract Mock', () => {
  it('loads the cell, adds a platform member, reviews and publishes to the next revision', async () => {
    const ports = await mockPorts({ scenario: 'success' });
    const { result, shell, drafts } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: ports.edit, drafts: ports.drafts });

    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    expect(result.current.model.revision).toBe(7);
    expect(result.current.model.members.harness.map((row) => row.ref)).toEqual(['worker']);
    expect(result.current.model.run.cwd).toBe('/work/worker');
    expect(result.current.model.run.cwdEditable).toBe(false);
    expect(result.current.actions.onCwd).toBeUndefined();
    expect(result.current.actions.onAddHarness).toBeUndefined();
    expect(result.current.actions.onSetModel).toBeUndefined();
    expect(result.current.actions.onSetHarnessKind).toBeUndefined();
    await waitFor(() => expect(result.current.actions.onAddAdapter).toBeDefined());

    act(() => result.current.actions.onAddAdapter?.());
    expect(result.current.model.editor?.kind).toBe('adapter');
    const editor = result.current.model.editor;
    if (editor?.kind !== 'adapter') throw new Error('adapter editor expected');
    expect(editor.candidates.map((row) => row.name)).toEqual(['lark-example']);
    act(() => result.current.actions.onSetAdapter?.(editor.ref, 'lark-example'));
    act(() => result.current.actions.onCloseEditor());
    expect(drafts.get('agent:worker')?.draft.members.map((member) => member.ref)).toEqual(['worker', 'adapter']);

    act(() => result.current.actions.onReview?.());
    expect(result.current.model.review).toMatchObject({ kind: 'diff', from: 7, to: 8 });
    await act(async () => { result.current.actions.onPublish?.(); });

    await waitFor(() => expect(shell.toast).toHaveBeenCalledWith('已发布 · cell 版本 r8'));
    await waitFor(() => expect(result.current.model.review).toBeNull());
    expect(result.current.model.members.adapters).toEqual([]);
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it('keeps the draft on the conflict example and refreshes through the toast action back to the review sheet', async () => {
    const ports = await mockPorts({ scenario: 'success', cases: { 'agent.cell.update': 'revision-conflict' } });
    const { result, shell } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: ports.edit, drafts: ports.drafts });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));

    act(() => result.current.actions.onResponsibility?.('Reviews releases.'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });

    await waitFor(() => expect(result.current.model.publish.state).toBe('conflict'));
    expect(result.current.model.publish.current).toBe(7);
    const [notice] = shell.notify.mock.calls.at(-1)!;
    expect(notice.tone).toBe('warning');
    expect(notice.text).toBe('发布失败：cell 已是 r7。刷新后草稿还在，请重新确认。');
    expect(notice.action.label).toBe('刷新');
    expect(shell.toast).not.toHaveBeenCalled();
    const action = notice.action;

    await act(async () => { action.onSelect(); });
    await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
    expect(result.current.model.review?.kind).toBe('diff');
    expect(result.current.model.basics.responsibility).toBe('Reviews releases.');
  });

  it('creates an empty agent and opens its edit page by the id the daemon names it with', async () => {
    const ports = await mockPorts({ scenario: 'success' });
    const { result, shell } = harness({ mode: { kind: 'create' }, ports: ports.edit, drafts: ports.drafts });

    expect(result.current.model.status).toBe('ready');
    expect(result.current.model.run.startAfterCreate).toBeNull();
    act(() => result.current.actions.onName?.('Ops'));
    act(() => result.current.actions.onCwd?.('/work/ops'));
    await act(async () => { result.current.actions.onCreate?.(); });

    await waitFor(() => expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'worker' }));
    expect(shell.toast).toHaveBeenCalledWith('已创建 Ops');
    expect(ports.drafts.get('agent:worker')).toBeUndefined();
  });
});

describe('edit controller edge cases on fake ports', () => {
  it('moves the draft to the new agent and opens its edit page when the cell write after create fails (decision #9)', async () => {
    const ports: AgentEditPorts = {
      create: vi.fn(async () => ({ agentId: 'a.ops', actor: 'ops' })),
      cellGet: vi.fn(async () => got({ cellId: 'c.2', revision: 1, members: [], params: {} })),
      cellUpdate: vi.fn(async () => { throw new AgentRequestError('INVALID_ARGUMENT', 'invalid cell structure', 'dispatched'); }),
    };
    const saveCreatedAvatar = vi.fn(async () => null);
    const { result, shell, drafts } = harness({ mode: { kind: 'create' }, ports, saveCreatedAvatar });

    act(() => result.current.actions.onName?.('Ops'));
    act(() => result.current.actions.onResponsibility?.('Keeps the lights on.'));
    await act(async () => { result.current.actions.onCreate?.(); });

    expect(ports.create).toHaveBeenCalledWith({ name: 'Ops', cwd: null });
    expect(saveCreatedAvatar).toHaveBeenCalledWith('a.ops');
    expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.ops' });
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: '已创建 Ops，但参数或 cell 结构未通过校验，修改未执行。' });
    expect(shell.toast).not.toHaveBeenCalled();
    expect(drafts.get('agent:a.ops')?.draft.responsibility).toBe('Keeps the lights on.');
    expect(drafts.get('agent:a.ops')?.base?.revision).toBe(1);
    expect(drafts.get('create')?.displayName ?? '').toBe('');
  });

  it('reports a created Agent without claiming a start that was not accepted', async () => {
    const drafts = createAgentDraftStore();
    drafts.set('create', {
      base: null, draft: draftFromCell(cellAt(1)), displayName: 'builder', cwd: '', startAfterCreate: true, tab: 'basics',
    });
    const start = vi.fn(async () => ({ accepted: false, running: false, warnings: [] }));
    const { result, shell } = harness({ mode: { kind: 'create' }, drafts, ports: {
      create: async () => ({ agentId: 'a.builder', actor: 'builder' }),
      cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn().mockResolvedValue({ revision: 2 }), start,
    } });
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(start).toHaveBeenCalledWith('a.builder');
    expect(shell.toast).toHaveBeenCalledWith('已创建 builder');
    expect(shell.toast).not.toHaveBeenCalledWith(expect.stringContaining('正在启动'));
  });

  it('reports an avatar failure after create through the same edit-page path', async () => {
    const ports: AgentEditPorts = { create: vi.fn(async () => ({ agentId: 'a.ops', actor: 'ops' })) };
    const { result, shell } = harness({
      mode: { kind: 'create' },
      ports,
      saveCreatedAvatar: async () => '头像没有保存。',
    });
    act(() => result.current.actions.onName?.('Ops'));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.ops' });
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: '已创建 Ops，但头像没有保存。' });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('says 创建结果未知 without retrying, offering contacts only when that page exists', async () => {
    const unknown = async () => { throw new AgentRequestError('TRANSPORT_FAILED', 'socket closed', 'unknown'); };
    const ports: AgentEditPorts = { create: vi.fn(unknown) };
    const onOpenContacts = vi.fn();
    const first = harness({ mode: { kind: 'create' }, ports, onOpenContacts });
    act(() => first.result.current.actions.onName?.('Ops'));
    await act(async () => { first.result.current.actions.onCreate?.(); });
    expect(ports.create).toHaveBeenCalledTimes(1);
    const notice = first.shell.notify.mock.calls[0]![0];
    expect(notice).toMatchObject({ tone: 'error', text: '创建结果未知', action: { label: '去通讯录查看' } });
    notice.action.onSelect();
    expect(onOpenContacts).toHaveBeenCalled();
    expect(first.result.current.model.creating).toBe(false);
    expect(first.result.current.model.basics.displayName).toBe('Ops');

    const second = harness({ mode: { kind: 'create' }, ports: { create: vi.fn(unknown) } });
    act(() => second.result.current.actions.onName?.('Ops'));
    await act(async () => { second.result.current.actions.onCreate?.(); });
    expect(second.shell.notify.mock.calls[0]![0].action).toBeUndefined();
  });

  it('treats an unknown publish as published when 刷新 finds the next revision holding the draft', async () => {
    let current = cellAt(4);
    const ports: AgentEditPorts = {
      cellGet: vi.fn(async () => got(current)),
      cellUpdate: vi.fn(async () => { throw new AgentRequestError('TRANSPORT_FAILED', 'timeout', 'unknown'); }),
    };
    const { result, shell } = harness({ ports });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onResponsibility?.('Ships builds.'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(result.current.model.publish.state).toBe('unknown');
    expect(ports.cellUpdate).toHaveBeenCalledTimes(1);

    current = cellAt(5, { responsibility: 'Ships builds.' });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(shell.toast).toHaveBeenCalledWith('已发布 · cell 版本 r5');
    expect(result.current.model.review).toBeNull();
    expect(result.current.model.revision).toBe(5);
  });

  it('deduplicates concurrent refreshes after an unknown cell write and ignores an obsolete refresh', async () => {
    const reads: ((value: AgentCellGetResult) => void)[] = [];
    const cellGet = vi.fn(async () => got(cellAt(4)))
      .mockResolvedValueOnce(got(cellAt(4)))
      .mockImplementation(() => new Promise((resolve) => { reads.push(resolve); }));
    const cellUpdate = vi.fn(async () => { throw new AgentRequestError('TRANSPORT_FAILED', 'timeout', 'unknown'); });
    const { result, shell, unmount } = harness({ ports: { cellGet, cellUpdate } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onResponsibility?.('Ships builds.'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    act(() => {
      result.current.actions.onRefresh();
      result.current.actions.onRefresh();
    });
    expect(reads).toHaveLength(1);
    unmount();
    await act(async () => { reads[0]?.(got(cellAt(5, { responsibility: 'Ships builds.' }))); });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('keeps a pending name when refresh proves only the unknown cell write landed', async () => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const cellGet = vi.fn().mockResolvedValueOnce(got(cellAt(4))).mockResolvedValue(got(cellAt(5, { responsibility: 'Ships builds.' })));
    const rename = vi.fn();
    const { result, shell, drafts } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: {
      list: edit.list, cellGet, rename,
      cellUpdate: async () => { throw new AgentRequestError('TRANSPORT_FAILED', 'timeout', 'unknown'); },
    } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onName?.('builder'));
    act(() => result.current.actions.onResponsibility?.('Ships builds.'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.review?.kind).toBe('diff');
    expect(drafts.get('agent:worker')?.displayName).toBe('builder');
    expect(result.current.model.revision).toBe(5);
    expect(rename).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it.each([false, true])('preserves a refused rename and does not resend a saved cell (cell write: %s)', async (changeCell) => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const cellGet = vi.fn(async () => got(cellAt(4)));
    const rename = vi.fn(async () => { throw new AgentRequestError('AGENT_EXISTS', 'taken', 'dispatched'); });
    const cellUpdate = vi.fn().mockResolvedValue({ revision: 5 });
    const { result, shell, drafts } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: { list: edit.list, cellGet, rename, cellUpdate } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onName?.('builder'));
    if (changeCell) act(() => result.current.actions.onResponsibility?.('Ships builds.'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(rename).toHaveBeenCalledWith('worker', 'builder');
    expect(result.current.model.basics.displayName).toBe('builder');
    expect(drafts.get('agent:worker')?.displayName).toBe('builder');
    expect(shell.toast).not.toHaveBeenCalled();
    act(() => result.current.actions.onName?.('other'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(rename).toHaveBeenLastCalledWith('worker', 'other');
    expect(cellUpdate).toHaveBeenCalledTimes(changeCell ? 1 : 0);
  });

  it('asks for readback before another rename when the prior result is unknown', async () => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const rename = vi.fn(async () => { throw new AgentRequestError('AGENT_ERROR', 'unsettled', 'dispatched'); });
    const cellUpdate = vi.fn();
    const { result, rerender, unmount, input, drafts } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: {
      list: edit.list, cellGet: async () => got(cellAt(4)), rename, cellUpdate,
    } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onName?.('builder'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(result.current.model.publish.state).toBe('unknown');
    act(() => result.current.actions.onBackToEdit());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(rename).toHaveBeenCalledTimes(1);
    rerender({ ...input, ports: { ...input.ports, list: async () => { throw new Error('list unavailable'); } } });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.publish.state).toBe('unknown');
    unmount();
    const reentered = harness({ mode: input.mode, ports: input.ports, drafts });
    await waitFor(() => expect(reentered.result.current.model.status).toBe('ready'));
    expect(reentered.result.current.model.basics.displayName).toBe('builder');
    expect(rename).toHaveBeenCalledTimes(1);
    expect(cellUpdate).not.toHaveBeenCalled();
  });

  it('keeps a whitespace-only rename visible and warns without sending it', async () => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const rename = vi.fn();
    const cellUpdate = vi.fn();
    const { result, shell } = harness({ mode: { kind: 'edit', agentId: 'worker' }, ports: { ...edit, rename, cellUpdate } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onName?.('   '));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(result.current.model.basics.displayName).toBe('   ');
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: expect.stringContaining('名字') });
    expect(rename).not.toHaveBeenCalled();
    expect(cellUpdate).not.toHaveBeenCalled();
  });

  it('rebases onto a refreshed cell that holds someone else\'s change after an unknown publish', async () => {
    let current = cellAt(4);
    const ports: AgentEditPorts = {
      cellGet: vi.fn(async () => got(current)),
      cellUpdate: vi.fn(async () => { throw new AgentRequestError('TRANSPORT_FAILED', 'timeout', 'unknown'); }),
    };
    const { result } = harness({ ports });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onResponsibility?.('Ships builds.'));
    await act(async () => { result.current.actions.onPublish?.(); });

    current = cellAt(5, { 'cell.entry': 'lead', responsibility: 'Updates dependencies.' });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.review).toMatchObject({ kind: 'diff', overlaps: ['职责'] });
    expect(result.current.model.revision).toBe(5);
    expect(result.current.model.basics.responsibility).toBe('Ships builds.');
  });

  it.each(['done', 'ask'] as const)('retargets a routed connection when its trigger changes to %s', async (on) => {
    const cell: CellDocument = {
      ...cellAt(2, { 'cell.connections': [{ from: 'lead', on: 'user', to: 'lark', route: 'chat-a' }] }),
      members: [...cellAt(2).members, { ref: 'helper', role: 'harness' }, { ref: 'lark', role: 'adapter' }],
    };
    const { result, drafts } = harness({ ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onEditConnection?.(0, { on }));
    expect(drafts.get('agent:a.lead')?.draft.connections?.[0]).toMatchObject({ from: 'lead', on: [on], to: 'helper', route: null });
    act(() => result.current.actions.onEditConnection?.(0, { from: 'helper' }));
    expect(drafts.get('agent:a.lead')?.draft.connections?.[0]).toMatchObject({ from: 'helper', on: [on], to: 'lead', route: null });
  });

  it('makes structure read-only when the daemon answers USER_AGENT_IMMUTABLE', async () => {
    const ports: AgentEditPorts = {
      cellGet: async () => got(cellAt(2)),
      cellUpdate: async () => { throw new AgentRequestError('USER_AGENT_IMMUTABLE', 'user agent', 'dispatched'); },
      adapters: async () => [{ adapterId: 'lark', name: 'lark', agent: null, online: true }],
    };
    const { result, shell } = harness({ ports });
    await waitFor(() => expect(result.current.actions.onAddAdapter).toBeDefined());
    act(() => result.current.actions.onResponsibility?.('x'));
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(result.current.model.readOnlyStructure).toBe(true);
    expect(result.current.actions.onAddAdapter).toBeUndefined();
    expect(result.current.actions.onOpenMember).toBeUndefined();
    expect(result.current.actions.onAddConnection).toBeUndefined();
    expect(result.current.actions.onOpenConnection).toBeUndefined();
    expect(result.current.actions.onSetEntry).toBeUndefined();
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'error', text: '用户 Agent 不允许修改核心结构，本次修改未执行。' });
  });

  it('stops a responsibility over 500 characters before any request', async () => {
    const ports: AgentEditPorts = { cellGet: async () => got(cellAt(2)), cellUpdate: vi.fn() };
    const { result } = harness({ ports });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onTab('flow'));
    act(() => result.current.actions.onResponsibility?.('x'.repeat(501)));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(ports.cellUpdate).not.toHaveBeenCalled();
    expect(result.current.model.basics.responsibilityError).toBe('职责最多 500 个字，发布未执行。');
    expect(result.current.model.tab).toBe('basics');
    expect(result.current.model.review).toBeNull();
  });

  it('shows a deleted agent as gone and other read failures with the declared text', async () => {
    const gone = harness({ ports: { cellGet: async () => { throw new AgentRequestError('AGENT_NOT_FOUND', 'missing', 'dispatched'); } } });
    await waitFor(() => expect(gone.result.current.model.status).toBe('gone'));
    const failed = harness({ ports: { cellGet: async () => { throw new AgentRequestError('PORT_OVERLOADED', 'busy', 'dispatched'); } } });
    await waitFor(() => expect(failed.result.current.model.status).toBe('error'));
    expect(failed.result.current.model.error).toBe('daemon 过载，请求未执行。');
  });

  it('reuses a stored draft made against the same revision and rebases one made against an older base', async () => {
    const drafts = createAgentDraftStore();
    const kept = setResponsibility(draftFromCell(cellAt(3)), 'Kept.');
    drafts.set('agent:a.lead', { base: cellAt(3), draft: kept, displayName: 'Lead', cwd: '', startAfterCreate: false, tab: 'run' });
    const write = { cellUpdate: async () => { throw new Error('unused'); } };
    const same = harness({ ports: { cellGet: async () => got(cellAt(3)), ...write }, drafts });
    await waitFor(() => expect(same.result.current.model.status).toBe('ready'));
    expect(same.result.current.model.basics.responsibility).toBe('Kept.');
    expect(same.result.current.model.tab).toBe('run');
    same.unmount();

    const newer = harness({ ports: { cellGet: async () => got(cellAt(4, { 'cell.entry': 'lead' })), ...write }, drafts });
    await waitFor(() => expect(newer.result.current.model.status).toBe('ready'));
    expect(newer.result.current.model.revision).toBe(4);
    expect(newer.result.current.model.basics.responsibility).toBe('Kept.');
  });

  it('discards back to the cell and leaves out every write action without its port', async () => {
    const { result, shell, drafts } = harness({ ports: { cellGet: async () => got(cellAt(2)), cellUpdate: async () => { throw new Error('unused'); } } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onResponsibility?.('Draft.'));
    expect(result.current.model.dirty).toBe(true);
    act(() => result.current.actions.onDiscard?.());
    expect(shell.toast).toHaveBeenCalledWith('已放弃改动');
    expect(result.current.model.dirty).toBe(false);
    expect(drafts.get('agent:a.lead')?.draft.responsibility ?? null).toBeNull();

    const readOnly = harness({ ports: { cellGet: async () => got(cellAt(2)) } });
    await waitFor(() => expect(readOnly.result.current.model.status).toBe('ready'));
    const actions = readOnly.result.current.actions;
    expect([actions.onReview, actions.onPublish, actions.onDiscard, actions.onResponsibility, actions.onAddAdapter, actions.onCreate])
      .toEqual([undefined, undefined, undefined, undefined, undefined, undefined]);
    expect(actions.onOpenMember).toBeUndefined();
    expect(actions.onAddConnection).toBeUndefined();
    expect(actions.onOpenConnection).toBeUndefined();
    expect(actions.onSetEntry).toBeUndefined();
  });
});

describe('agents route module ports and availability', () => {
  const base = { capabilities: {} as never, authenticated: true, composition: {} as never };

  it('offers agent-edit only when connected and agent.cell.get is callable', async () => {
    const ports = await mockPorts({ scenario: 'success' });
    const edit = agentsModule.available?.['agent-edit'];
    const all = { agents: ports, avatar: {} };
    expect(edit?.({ ...base, ports: all, canCall: () => true })).toBe(true);
    expect(edit?.({ ...base, ports: all, canCall: (method) => method !== 'agent.cell.get' })).toBe(false);
    expect(edit?.({ ...base, ports: undefined, canCall: () => true })).toBe(false);
  });

  it('offers agent-create only when connected and agent.create is callable', async () => {
    const ports = await mockPorts({ scenario: 'success' });
    const create = agentsModule.available?.['agent-create'];
    const all = { agents: ports, avatar: {} };
    expect(create?.({ ...base, ports: all, canCall: (method) => method === 'agent.create' })).toBe(true);
    expect(create?.({ ...base, ports: all, canCall: (method) => method !== 'agent.create' })).toBe(false);
    expect(create?.({ ...base, ports: undefined, canCall: () => true })).toBe(false);
  });

  it('leaves out a port the catalog refuses', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const refusing = (method: string) => (method === 'agent.cell.update' || method === 'adapter.list'
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true });
    const ports = createAgentPorts({ client: bootstrap.connection.client, methodAccess: refusing });
    expect(ports.edit.cellGet).toBeDefined();
    expect(ports.edit.cellUpdate).toBeUndefined();
    expect(ports.edit.adapters).toBeUndefined();
    expect(createAgentPorts({ client: bootstrap.connection.client, methodAccess: refusing })).toBe(ports);
  });
});
