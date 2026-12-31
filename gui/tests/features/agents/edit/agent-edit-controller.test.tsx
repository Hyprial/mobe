/**
 * GUI rework P2 layer 4 (2026-12-09; P2-plan §1.1, §1.5, §1.6, §5.1, owner decisions #9–#12): the edit page controller.
 * The round trip runs the real ports against the in-browser Contract Mock (load → edit → review → publish, the revision
 * conflict example, create). Fake ports cover what the examples cannot select: a second-step failure after create, an
 * unknown create or publish outcome, a user agent, the responsibility limit, a deleted agent and stored drafts.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DomainError } from '../../../../src/client';
import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import { agentsModule } from '../../../../src/app/routes/agents';
import { connectContractMock } from '../../../../src/dev/contract-mock/index';
import { AgentRequestError } from '../../../../src/features/agents/impl/api/agent-writes';
import type { AgentModelConfigureRequest, AgentModelStatus } from '../../../../src/features/agents/impl/api/model-binding';
import { draftFromCell, setResponsibility, type CellDocument } from '../../../../src/features/agents/impl/edit/cell-draft';
import { prepareAssistantDraft, draftKey, draftStoreFor, createAgentDraftStore, type AgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import {
  useAgentEditController,
  type AgentEditControllerInput,
  type AgentEditPorts,
} from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';
import { prepareLaunch } from '../../../../src/features/agents/impl/launch/prepare';
import { describeCatalogFailure } from '../../../../src/features/agents/impl/edit/model/failure';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import type { Selection } from '../../../../src/dev/contract-mock/index';

const added = expect.stringMatching(/^harness-[0-9a-z]{4}$/);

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

function launchModelPorts(agentId = 'a.lead', harness: 'claude' | 'pi' = 'claude') {
  return {
    readMember: vi.fn(async () => ({
      agentId,
      member: 'lead',
      binding: {
        bindingRef: 'binding-1', bindingRevision: 1,
        configuration: { harness, model: 'test/model', intentDigest: 'digest', schemaVersion: 2 as const },
      },
      operation: null,
      cell: { revision: 1, intentMatches: true },
      cleanupPending: false,
    })),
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

afterEach(() => {
  vi.useRealTimers();
});

describe('edit controller against the Contract Mock', () => {
  it('distinguishes a live named member from an absent runtime snapshot and ignores other devices', async () => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const [agent] = await edit.list!();
    const row = { ...agent!, actor: 'desk', agentId: 'a.lead', uri: 'agent:owner:node:desk' };
    const cell = { ...cellAt(1), members: [{ ref: 'lead', role: 'harness' }, { ref: 'other', role: 'harness' }] };
    const targets = async () => ['agent:owner:node:desk@lead', 'agent:owner:foreign:desk@other'].map(targetUri => ({
      targetKind: 'agent' as const, targetUri, actor: targetUri, deliverable: true as const, status: 'online',
    }));
    const { result } = harness({ ports: { cellGet: async () => got(cell), list: async () => [row], targets } });
    await waitFor(() => expect(result.current.model.members.harness.map(m => m.runtime)).toEqual(['online', 'uncreated']));
  });

  it('refreshes an initially unavailable runtime when the directory becomes current', async () => {
    let row: AgentDirectoryRow = {
      actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
      host: 'this-device', provider: 'pi', model: 'model', harness: 'pi', preferredHarness: 'pi', capabilities: [],
      runState: { runtime: 'unknown' as const }, cwd: '/work/old', homeMtimeMs: null, createdAtMs: null,
      hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
    };
    const list = vi.fn(async () => [row]);
    const { result } = harness({
      sessionIdentity: 'alice', ports: { cellGet: async () => got(cellAt(1)), list },
    });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    expect(result.current.model.run.runState).toBeNull();
    row = { ...row, runState: { runtime: 'online' as const } };
    await waitFor(() => expect(result.current.model.run.runState).toBe('运行中 · this-device'), { timeout: 8000 });
    expect(list).toHaveBeenCalledTimes(2);
  });

  it.each([true, undefined])('opens the member that waits for a model only when the list line asks for it: %s', async (chooseModel) => {
    const { edit } = await mockPorts({ scenario: 'success' });
    const [agent] = await edit.list!();
    const row = { ...agent!, agentId: 'a.lead', waitingForModel: [{ member: 'other' }] };
    const cell = { ...cellAt(1), members: [{ ref: 'lead', role: 'harness' }, { ref: 'other', role: 'harness' }] };
    const { result } = harness({
      mode: { kind: 'edit', agentId: 'a.lead', tab: 'members', ...(chooseModel ? { chooseModel } : {}) },
      ports: { cellGet: async () => got(cell), list: async () => [row] },
    });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    if (!chooseModel) {
      expect(result.current.model.editor).toBeNull();
      return;
    }
    expect(result.current.model.editor).toMatchObject({ kind: 'harness', ref: 'other' });
    act(() => result.current.actions.onCloseEditor());
    expect(result.current.model.editor).toBeNull();
  });

  it('keeps the existing harness as entry when adding another harness to a cell without cell.entry', async () => {
    const cell = cellAt(4);
    const { result, drafts } = harness({
      ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() },
      modelPorts: { readMember: vi.fn(), configureMember: vi.fn() },
    });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));

    act(() => result.current.actions.onAddHarness?.());

    expect(result.current.model.members.entry).toEqual({ value: 'lead', options: ['lead', added] });
    expect(drafts.get('agent:a.lead')?.draft.entry).toBe('lead');
  });

  it('gives the member added to each draft a name of its own', async () => {
    const refs: string[] = [];
    for (const agentId of ['a.one', 'a.two']) {
      const { result } = harness({
        mode: { kind: 'edit', agentId },
        ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn() },
        modelPorts: { readMember: vi.fn(), configureMember: vi.fn() },
      });
      await waitFor(() => expect(result.current.model.status).toBe('ready'));
      act(() => result.current.actions.onAddHarness?.());
      refs.push((result.current.model.editor as { ref: string }).ref);
    }
    expect(refs).toEqual([added, added]);
    expect(refs[0]).not.toBe(refs[1]);
  });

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
    expect(result.current.model.review).toMatchObject({ kind: 'diff', from: 7 });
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

  it('opens an editable task draft and keeps it separate from other clients', async () => {
    const client = {};
    expect(prepareAssistantDraft(client, 'todo', 'user:alice')).toBe(true);
    expect(prepareAssistantDraft(client, 'packing', 'user:alice')).toBe(false);
    expect(draftStoreFor({}).get('create')).toBeUndefined();
    const ports = await mockPorts({ scenario: 'success' });
    const { result, drafts } = harness({ mode: { kind: 'create' }, ports: ports.edit, drafts: draftStoreFor(client) });
    expect(result.current.model.basics.displayName).toBe('待办助手');
    expect(result.current.model.basics.responsibility).toBe('整理待办并安排先后顺序');
    act(() => result.current.actions.onResponsibility?.(''));
    expect(result.current.actions.onCreate).toBeUndefined();
    act(() => result.current.actions.onResponsibility?.('清理待办'));
    expect(result.current.actions.onCreate).toBeDefined();
    expect(drafts.get('create')?.startAfterCreate).toBe(false);
  });

  it('creates an empty agent and opens its edit page by the id the daemon names it with', async () => {
    const ports = await mockPorts({ scenario: 'success' });
    const { result, shell } = harness({ mode: { kind: 'create' }, ports: ports.edit, drafts: ports.drafts });

    expect(result.current.model.status).toBe('ready');
    expect(result.current.model.run.startAfterCreate).toBeNull();
    act(() => result.current.actions.onName?.('Ops'));
    act(() => result.current.actions.onCwd?.('/work/ops'));
    await act(async () => { result.current.actions.onCreate?.(); });

    await waitFor(() => expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.worker' + 'a'.repeat(20), focusTitle: true }));
    expect(ports.drafts.creation).toMatchObject({ title: '已创建 worker' });
    expect(shell.toast).not.toHaveBeenCalled();
    expect(ports.drafts.get('agent:worker')).toBeUndefined();
  });
});

describe('manual model edits', () => {
  const unbound = {
    agentId: 'a.lead', member: 'lead', binding: null, operation: null,
    cell: { revision: 4, intentMatches: null }, cleanupPending: false,
  } as const;

  function receipt(request: AgentModelConfigureRequest, revision: number): AgentModelStatus {
    const bindingRevision = request.expectedBindingRevision + 1;
    return {
      ...unbound,
      member: request.member,
      binding: { bindingRef: 'binding', bindingRevision, configuration: { ...request.configuration, schemaVersion: 2, intentDigest: 'digest' } },
      cell: { revision, intentMatches: true },
      operation: {
        operationId: request.operationId, phase: 'finalized', expectedBindingRevision: request.expectedBindingRevision,
        expectedCellRevision: request.expectedCellRevision, resultBindingRevision: bindingRevision,
      },
    };
  }

  it('replaces a member named harness with a new name that is the entry and can start', async () => {
    let cell: CellDocument = {
      cellId: 'c.1', revision: 3, members: [{ ref: 'harness', role: 'harness' }],
      params: { 'cell.members': { harness: { kind: 'claude' } }, 'cell.entry': 'harness' },
    };
    let bound: AgentModelStatus | undefined;
    const cellUpdate = vi.fn(async (params: Parameters<NonNullable<AgentEditPorts['cellUpdate']>>[0]) => {
      cell = { ...cell, revision: 4, members: params.members!, params: params.params! } as CellDocument;
      return { revision: 4, ok: true as const, appliedRevision: 4, cellId: cell.cellId, state: 'active' as const };
    });
    const readMember = vi.fn(async ({ member }: { member: string }) => bound
      ?? { ...unbound, member, cell: { revision: cell.revision, intentMatches: null } });
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      cell = { ...cell, revision: 6, params: { ...cell.params, 'cell.members': { [request.member]: { kind: 'claude', model: 'test/m1' } } } };
      bound = receipt(request, 6);
      return bound;
    });
    const { result } = harness({
      ports: { cellGet: async () => got(cell), cellUpdate }, modelPorts: { readMember, configureMember },
    });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));

    act(() => result.current.actions.onRemoveMember?.('harness'));
    act(() => result.current.actions.onAddHarness?.());
    const ref = (result.current.model.editor as { ref: string }).ref;
    expect(ref).toEqual(added);
    act(() => result.current.actions.onSetModel?.(ref, 'test/m1'));
    await act(async () => { result.current.actions.onPublish?.(); });

    expect(cellUpdate).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ members: [{ ref, role: 'harness' }] }));
    const sent = cellUpdate.mock.calls[0]![0].params!;
    expect([ref, undefined]).toContain(sent['cell.entry']);
    expect(Object.keys(sent['cell.members'] as object)).not.toContain('harness');
    const agent = { actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', preferredHarness: null } as never;
    await expect(prepareLaunch({ agent, name: 'a.lead', cell: cell as never, readMember: readMember as never, readCell: undefined,
      approve: async () => true, active: () => true }))
      .resolves.toEqual({ options: { member: ref, harness: 'claude' } });
  });

  it('sends the trimmed selection only at publish and keeps refused input over the committed cell', async () => {
    const cellUpdate = vi.fn();
    const readMember = vi.fn(async () => unbound);
    const configureMember = vi.fn(async () => {
      throw new AgentRequestError('TARGET_NOT_FOUND', 'raw error', 'dispatched', { reason: 'model-not-found' });
    });
    const { result, shell } = harness({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onOpenMember?.('lead'));
    await waitFor(() => expect(result.current.actions.onSetModel).toBeDefined());
    act(() => result.current.actions.onSetModel?.('lead', '  group/missing  '));
    expect(configureMember).not.toHaveBeenCalled();
    act(() => result.current.actions.onReview?.());
    expect(result.current.model.review?.kind).toBe('diff');
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(configureMember).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      name: 'a.lead', member: 'lead', expectedBindingRevision: 0, expectedCellRevision: 4,
      configuration: { harness: 'claude', model: 'group/missing' },
    }));
    expect(cellUpdate).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'error', text: '目录里没有这个模型 ID。' });
    expect(result.current.model.editor).toMatchObject({ kind: 'harness', model: '  group/missing  ' });
  });

  it.each([null, 0, -1, 1.5])('disables model publish when status reports cell revision %s', async (revision) => {
    const cellUpdate = vi.fn();
    const configureMember = vi.fn();
    const readMember = vi.fn(async () => ({ ...unbound, cell: { ...unbound.cell, revision } }));
    const { result, shell } = harness({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    expect(readMember).toHaveBeenCalledWith({ name: 'a.lead', member: 'lead' });
    expect(result.current.model.editor).toMatchObject({ kind: 'harness', modelSaveBlocked: 'Cell 尚未就绪' });
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => result.current.actions.onReview?.());
    expect(result.current.model.modelSaveBlocked).toBe('Cell 尚未就绪');
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(configureMember).not.toHaveBeenCalled();
    expect(cellUpdate).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('stops if the Cell becomes unavailable between editor read and publish', async () => {
    const readMember = vi.fn<() => Promise<AgentModelStatus>>()
      .mockResolvedValueOnce(unbound)
      .mockResolvedValue({ ...unbound, cell: { revision: null, intentMatches: null } });
    const configureMember = vi.fn();
    const { result, shell } = harness({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(configureMember).not.toHaveBeenCalled();
    expect(result.current.model.editor).toMatchObject({ modelSaveBlocked: 'Cell 尚未就绪', model: 'group/work' });
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: 'Cell 尚未就绪' });
  });

  it('does not configure if the editor closes while the publish status read is in flight', async () => {
    let finishRead!: (status: AgentModelStatus) => void;
    const readMember = vi.fn<() => Promise<AgentModelStatus>>()
      .mockResolvedValueOnce(unbound)
      .mockImplementationOnce(() => new Promise((resolve) => { finishRead = resolve; }));
    const configureMember = vi.fn();
    const { result, unmount, drafts } = harness({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => result.current.actions.onReview?.());
    act(() => result.current.actions.onPublish?.());
    expect(readMember).toHaveBeenCalledTimes(2);
    unmount();
    await act(async () => { finishRead(unbound); });
    expect(configureMember).not.toHaveBeenCalled();
    expect(drafts.get('agent:a.lead')?.modelEdits?.lead?.model).toBe('group/work');
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
  });

  it.each([true, false])('keeps the single chosen member as entry when create adds a self member, start=%s', async (enabled) => {
    const uri = 'agent:owner:device:a.lead';
    let cell: CellDocument = { cellId: 'c.1', revision: 3, members: [{ ref: uri, role: 'harness' }], params: {} };
    let bound: AgentModelStatus | undefined;
    const cellUpdate: NonNullable<AgentEditPorts['cellUpdate']> = vi.fn(async (params) => {
      cell = { ...cell, revision: 4, members: params.members!, params: params.params! };
      return { revision: 4, ok: true as const, appliedRevision: 4, cellId: cell.cellId, state: 'active' as const };
    });
    const start = vi.fn(async () => ({ accepted: true, running: true, warnings: [] }));
    const readMember = vi.fn(async ({ member }: { member: string }) => bound ?? { ...unbound, member });
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      cell = { ...cell, revision: 6, params: { ...cell.params, 'cell.members': { [request.member]: { kind: 'claude', model: 'test/m1' } } } };
      bound = receipt(request, 6);
      return bound;
    });
    const { result, drafts } = harness({
      mode: { kind: 'create' },
      ports: { create: async () => ({ actor: 'lead', agentId: 'a.lead', uri }), cellGet: async () => got(cell), cellUpdate, start },
      modelPorts: { readMember, configureMember },
    });
    act(() => result.current.actions.onName?.('lead'));
    act(() => result.current.actions.onAddHarness?.());
    const ref = (result.current.model.editor as { ref: string }).ref;
    expect(ref).toEqual(added);
    act(() => result.current.actions.onSetModel?.(ref, 'test/m1'));
    act(() => result.current.actions.onStartAfterCreate?.(enabled));
    await act(async () => {
      result.current.actions.onCreate?.();
      result.current.actions.onCreate?.();
    });
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(cell.params['cell.entry']).toBe(ref);
    expect(drafts.creation?.launch).toBe(enabled ? '启动成功，运行中。' : '未请求启动。');
    if (enabled) {
      expect(start).toHaveBeenCalledExactlyOnceWith('a.lead', { member: ref, harness: 'claude' });
    } else {
      expect(start).not.toHaveBeenCalled();
    }
  });

  it('carries a refused model from create to edit without starting the Agent', async () => {
    const create = vi.fn(async () => ({ agentId: 'a.lead', actor: 'lead' }));
    const cellUpdate = vi.fn(async (): Promise<Awaited<ReturnType<NonNullable<AgentEditPorts['cellUpdate']>>>> => ({
      ok: true, revision: 4, appliedRevision: 3, cellId: 'c.1', state: 'active',
    }));
    const start = vi.fn();
    const readMember = vi.fn(async ({ member }: { member: string }) => ({ ...unbound, member }));
    const configureMember = vi.fn(async (_request: AgentModelConfigureRequest) => {
      throw new AgentRequestError('TARGET_NOT_FOUND', 'raw error', 'dispatched', { reason: 'model-not-found' });
    });
    const { result, shell, drafts } = harness({
      mode: { kind: 'create' },
      ports: { create, cellGet: async () => got({ ...cellAt(3), members: [], params: {} }), cellUpdate, start },
      modelPorts: { readMember, configureMember },
    });
    act(() => result.current.actions.onName?.('Ops'));
    act(() => result.current.actions.onAddHarness?.());
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(create).not.toHaveBeenCalled();
    const ref = (result.current.model.editor as { ref: string }).ref;
    expect(ref).toEqual(added);
    act(() => result.current.actions.onSetHarnessKind?.(ref, 'jev'));
    act(() => result.current.actions.onSetModel?.(ref, '  typesafe/jev-latest  '));
    await act(async () => {
      result.current.actions.onCreate?.();
      result.current.actions.onCreate?.();
    });
    expect(create).toHaveBeenCalledExactlyOnceWith({ name: 'Ops', cwd: null });
    expect(cellUpdate).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ members: [{ ref, role: 'harness' }] }));
    expect(cellUpdate.mock.calls).toHaveLength(1);
    expect(configureMember).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      expectedCellRevision: 4, configuration: { harness: 'jev', model: 'typesafe/jev-latest' },
    }));
    expect(start).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
    expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.lead', focusTitle: true });
    expect(drafts.get('agent:a.lead')).toMatchObject({
      base: { revision: 4 }, modelEdits: { [ref]: { harness: 'jev', model: '  typesafe/jev-latest  ' } },
    });
  });

  it.each(['stable', 'binding', 'membership'])('checks a newer Cell read with %s after a finalized operation', async (change) => {
    let cell = cellAt(4);
    let committed: AgentModelStatus | undefined;
    const readMember = vi.fn(async ({ operationId }: { operationId?: string }) => {
      if (!committed || !operationId) return unbound;
      return {
        ...committed,
        cell: { revision: 6, intentMatches: true },
        binding: { ...committed.binding!, bindingRevision: change === 'binding' ? 2 : 1 },
      };
    });
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      committed = receipt(request, 5);
      cell = cellAt(6, { 'cell.members': { lead: { kind: 'claude', model: 'test/current' } } });
      if (change === 'membership') cell.members.push({ ref: 'peer', role: 'harness' });
      return committed;
    });
    const { result, shell, drafts } = harness({
      ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember },
    });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'test/current'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    const request = configureMember.mock.calls[0]![0];
    expect(configureMember).toHaveBeenCalledTimes(1);
    if (change !== 'membership') expect(readMember).toHaveBeenCalledWith({ name: 'a.lead', member: 'lead', operationId: request.operationId });
    if (change === 'stable') {
      expect(shell.toast).toHaveBeenCalledWith('已发布 · cell 版本 r6');
    } else {
      expect(shell.toast).not.toHaveBeenCalled();
      expect(drafts.get('agent:a.lead')?.pendingModel).toEqual(request);
    }
  });

  it('advances the cell CAS across confirmed writes and retains only the refused member draft', async () => {
    let cell: CellDocument = { ...cellAt(4), members: [{ ref: 'lead', role: 'harness' }, { ref: 'reviewer', role: 'harness' }] };
    const readMember = vi.fn(async ({ member }: { member: string }) => ({ ...unbound, member, cell: { ...unbound.cell, revision: cell.revision } }));
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      if (request.member === 'reviewer') throw new AgentRequestError('TARGET_NOT_FOUND', 'raw error', 'dispatched', { reason: 'model-not-found' });
      cell = { ...cell, revision: cell.revision + 1, params: { 'cell.members': { lead: { kind: 'claude', model: request.configuration.model } } } };
      return receipt(request, cell.revision);
    });
    const cellUpdate = vi.fn();
    const { result, shell, drafts } = harness({ ports: { cellGet: async () => got(cell), cellUpdate }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    await act(async () => { result.current.actions.onOpenMember?.('reviewer'); });
    act(() => result.current.actions.onSetHarnessKind?.('reviewer', 'pi'));
    act(() => result.current.actions.onSetModel?.('reviewer', 'group/missing'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(configureMember.mock.calls.map(([request]) => [request.member, request.expectedCellRevision])).toEqual([['lead', 4], ['reviewer', 5]]);
    expect(cellUpdate).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
    expect(result.current.model.revision).toBe(5);
    expect(drafts.get('agent:a.lead')?.modelEdits).toEqual({ reviewer: { harness: 'pi', model: 'group/missing' } });
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
  });

  it('reopens an unsettled model publish and confirms the original operation after readback', async () => {
    let cell = cellAt(4);
    let committed: AgentModelStatus | null = null;
    const readMember = vi.fn(async ({ operationId }: { operationId?: string }) => operationId && committed ? committed : unbound);
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      cell = cellAt(5, { 'cell.members': { lead: { kind: 'claude', model: request.configuration.model } } });
      committed = receipt(request, 5);
      throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
    });
    const input = { ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } };
    const initial = harness(input);
    await waitFor(() => expect(initial.result.current.model.status).toBe('ready'));
    await act(async () => { initial.result.current.actions.onOpenMember?.('lead'); });
    act(() => initial.result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => initial.result.current.actions.onReview?.());
    await act(async () => { initial.result.current.actions.onPublish?.(); });
    const [sent] = configureMember.mock.calls[0]!;
    expect(initial.drafts.get('agent:a.lead')?.pendingModel?.operationId).toBe(sent.operationId);
    initial.unmount();
    const resumed = harness({ ...input, drafts: initial.drafts });
    await waitFor(() => expect(resumed.result.current.model.publish.state).toBe('unknown'));
    await act(async () => { resumed.result.current.actions.onRefresh(); });
    expect(readMember).toHaveBeenLastCalledWith({ name: 'a.lead', member: 'lead', operationId: sent.operationId });
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(resumed.result.current.model.review).toBeNull();
    expect(resumed.shell.toast).toHaveBeenCalledExactlyOnceWith('已发布 · cell 版本 r5');
    expect(initial.drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
  });

  async function sendModel(input: Partial<AgentEditControllerInput> & { readonly ports: AgentEditPorts }) {
    const view = harness(input);
    const { result } = view;
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => result.current.actions.onReview?.());
    return view;
  }

  it.each([
    ['missing', 4], ['prepared', 4], ['prepared', null],
  ] as const)('reads a %s operation at r%s and retries the exact original request only on explicit action', async (phase, revision) => {
    let cell = cellAt(4);
    let sent: AgentModelConfigureRequest | null = null;
    const readMember = vi.fn(async ({ operationId }: { operationId?: string }) => {
      if (!operationId || !sent || phase === 'missing') return unbound;
      const operation = receipt(sent, 5).operation!;
      return { ...unbound, cell: { revision, intentMatches: null }, operation: { ...operation, phase: 'prepared' as const, resultBindingRevision: null } };
    });
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      if (sent === null) {
        sent = request;
        throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
      }
      cell = cellAt(5, { 'cell.members': { lead: { kind: 'claude', model: request.configuration.model } } });
      return receipt(request, 5);
    });
    const { result, shell, drafts } = await sendModel({ ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } });
    await act(async () => { result.current.actions.onPublish?.(); });
    expect(result.current.actions.onRetryModel).toBeUndefined();
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.publish.message).toContain(phase === 'missing' ? '未查到原请求' : '原请求已准备');
    expect(result.current.actions.onAbandonModel).toBeDefined();
    expect(configureMember).toHaveBeenCalledTimes(1);
    await act(async () => {
      result.current.actions.onRetryModel?.();
      result.current.actions.onRetryModel?.();
    });
    expect(configureMember.mock.calls).toEqual([[sent], [sent]]);
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
    expect(result.current.model.review).toBeNull();
    expect(shell.toast).toHaveBeenCalledExactlyOnceWith('已发布 · cell 版本 r5');
  });

  it('does not offer retry for an absent operation whose original Cell revision no longer matches', async () => {
    const readMember = vi.fn(async ({ operationId }: { operationId?: string }) => operationId
      ? { ...unbound, cell: { revision: 5, intentMatches: null } } : unbound);
    const configureMember = vi.fn(async (_: AgentModelConfigureRequest) => {
      throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
    });
    const { result, drafts } = await sendModel({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } });
    await act(async () => { result.current.actions.onPublish?.(); });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.publish).toMatchObject({ state: 'conflict', message: expect.stringContaining('修订已变化') });
    expect(result.current.actions.onRetryModel).toBeUndefined();
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
    expect(drafts.get('agent:a.lead')?.modelEdits?.lead?.model).toBe('group/work');
    expect(configureMember).toHaveBeenCalledTimes(1);
  });

  it('clears the pending request when abandoning it, and gives a modified intent a different ID', async () => {
    const configureMember = vi.fn(async (_: AgentModelConfigureRequest) => {
      throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
    });
    const { result, drafts } = await sendModel({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember: async () => unbound, configureMember } });
    await act(async () => { result.current.actions.onPublish?.(); });
    await act(async () => { result.current.actions.onRefresh(); });
    act(() => { result.current.actions.onAbandonModel?.(); });
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
    expect(result.current.model.review).toBeNull();
    await act(async () => { result.current.actions.onOpenMember?.('lead'); });
    act(() => result.current.actions.onSetModel?.('lead', 'group/other'));
    act(() => result.current.actions.onReview?.());
    await act(async () => { result.current.actions.onPublish?.(); });
    const [first, next] = configureMember.mock.calls;
    expect(next?.[0]).toMatchObject({ configuration: { model: 'group/other' } });
    expect(next?.[0].operationId).not.toBe(first?.[0].operationId);
  });

  it('clears only the refused request from the draft store after unmount', async () => {
    let reject!: (error: unknown) => void;
    const configureMember = vi.fn((_request: AgentModelConfigureRequest) => new Promise<AgentModelStatus>((_, fail) => { reject = fail; }));
    const { result, drafts, unmount, shell } = await sendModel({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember: async () => unbound, configureMember } });
    act(() => { result.current.actions.onPublish?.(); });
    await waitFor(() => expect(configureMember).toHaveBeenCalledTimes(1));
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeDefined();
    unmount();
    await act(async () => { reject(new AgentRequestError('TARGET_NOT_FOUND', 'opaque', 'dispatched', { reason: 'model-not-found' })); });
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
    expect(drafts.get('agent:a.lead')?.modelEdits?.lead?.model).toBe('group/work');
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it.each([null, 5] as const)('does not silently keep a terminal request locked when its observed revision is %s', async (revision) => {
    const cell = cellAt(4);
    let status = unbound as AgentModelStatus;
    const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
      status = { ...unbound, cell: { revision, intentMatches: null }, operation: {
        ...receipt(request, 5).operation!, phase: 'cancelled', resultBindingRevision: null,
      } };
      throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
    });
    const { result, drafts, shell } = await sendModel({ ports: { cellGet: async () => got(cell), cellUpdate: vi.fn() }, modelPorts: { readMember: async () => status, configureMember } });
    await act(async () => { result.current.actions.onPublish?.(); });
    await act(async () => { result.current.actions.onRefresh(); });
    expect(result.current.model.publish.state).toBe('conflict');
    expect(result.current.model.publish.message).toContain(revision === null ? 'Cell 尚未就绪' : '修订已变化');
    expect(drafts.get('agent:a.lead')?.pendingModel).toBeUndefined();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('blocks a second write after unknown settlement and refreshes by operation ID', async () => {
    const readMember = vi.fn(async () => unbound);
    const configureMember = vi.fn(async (_request: AgentModelConfigureRequest) => {
      throw new AgentRequestError('TRANSPORT_FAILED', 'lost', 'unknown');
    });
    const { result, shell } = harness({ ports: { cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn() }, modelPorts: { readMember, configureMember } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    act(() => result.current.actions.onOpenMember?.('lead'));
    await waitFor(() => expect(result.current.actions.onSetModel).toBeDefined());
    act(() => result.current.actions.onSetModel?.('lead', 'group/work'));
    act(() => result.current.actions.onReview?.());
    await act(async () => {
      result.current.actions.onPublish?.();
      result.current.actions.onPublish?.();
    });
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(result.current.model.publish.state).toBe('unknown');
    const [sent] = configureMember.mock.calls[0]!;
    await act(async () => { result.current.actions.onRefresh(); });
    expect(readMember).toHaveBeenLastCalledWith({ name: 'a.lead', member: 'lead', operationId: sent.operationId });
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(result.current.model.publish.state).toBe('unknown');
    expect(shell.toast).not.toHaveBeenCalled();
  });
});

describe('edit controller edge cases on fake ports', () => {
  it.each([
    ['directory display name in edit', 'edit', 'Lark 接管 Agent', 'Lark 接管 Agent'],
    ['directory display name in create', 'create', 'Lark 接管 Agent', 'Lark 接管 Agent'],
    ['missing directory row', 'edit', null, '…nopqrstuvwxy'],
    ['directory actor fallback', 'edit', 'agent:owner:device:legacy-actor', 'a.abcdefghijklmnopqrstuvwxy'],
    ['short URI without a directory row', 'edit', null, '…o:m:ops', 'agent:o:m:ops'],
  ] as const)('labels an occupied adapter using its %s', async (_case, kind, displayName, expected, holder?: string) => {
    const shared = await mockPorts({ scenario: 'success' });
    const rows = await shared.edit?.list?.();
    const current = rows?.find((row) => row.displayName === 'worker');
    if (!current) throw new Error('worker directory row expected');
    const agentId = 'a.abcdefghijklmnopqrstuvwxy';
    const uri = `agent:owner:device:${agentId}`;
    const directory = displayName === null ? [current] : [current, {
      ...current, agentId, uri, actor: displayName, displayName,
    }];
    const list = vi.fn(async () => directory);
    const adapters = vi.fn(async () => [
      { adapterId: 'lark-occupied', name: '已占用机器人', agent: holder ?? uri, online: true },
      { adapterId: 'lark-free', name: '空闲机器人', agent: null, online: true },
    ]);
    const mode = kind === 'edit' ? { kind, agentId: 'worker' } : { kind };
    const { result } = harness({ mode, ports: {
      list, adapters, create: vi.fn(), cellGet: async () => got(cellAt(4)), cellUpdate: vi.fn(),
    } });
    await waitFor(() => expect(result.current.model.status).toBe('ready'));
    await act(async () => { await adapters.mock.results[0]?.value; });
    act(() => result.current.actions.onAddAdapter?.());
    expect(result.current.model.editor).toMatchObject({
      kind: 'adapter',
      candidates: [{ adapterId: 'lark-free', name: '空闲机器人' }],
      occupied: [{ adapterId: 'lark-occupied', name: '已占用机器人', holder: `已绑定给 ${expected}` }],
    });
    expect(list).toHaveBeenCalledTimes(1);
  });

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
    expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.ops', focusTitle: true });
    expect(drafts.creation?.problems.join('')).toContain('参数或 cell 结构未通过校验，修改未执行。');
    expect(shell.toast).not.toHaveBeenCalled();
    expect(drafts.get('agent:a.ops')?.draft.responsibility).toBe('Keeps the lights on.');
    expect(drafts.get('agent:a.ops')?.base?.revision).toBe(1);
    expect(drafts.get('create')?.displayName ?? '').toBe('');
  });

  it('asks for the Magpie check when a model was chosen and keeps the form when it refuses (#2994)', async () => {
    const create = vi.fn(async () => {
      throw new AgentRequestError('SERVICE_UNAVAILABLE', 'raw', 'not-dispatched', { problem: 'not-running' });
    });
    const { result, shell } = harness({
      mode: { kind: 'create' }, ports: { create, cellGet: vi.fn(), cellUpdate: vi.fn() },
      modelPorts: { readMember: vi.fn(), configureMember: vi.fn() },
    });
    act(() => result.current.actions.onName?.('Ops'));
    act(() => result.current.actions.onAddHarness?.());
    const { ref } = result.current.model.editor as { ref: string };
    act(() => result.current.actions.onSetHarnessKind?.(ref, 'codex'));
    act(() => result.current.actions.onSetModel?.(ref, 'group/work'));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(create).toHaveBeenCalledExactlyOnceWith({ name: 'Ops', cwd: null, checkModels: true });
    expect(result.current.model.error).toMatch(/^Magpie 没有运行。/);
    expect(result.current.model.publish.state).toBe('idle');
    expect(result.current.model.basics.displayName).toBe('Ops');
    expect(shell.navigate).not.toHaveBeenCalled();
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
    }, modelPorts: { readMember: async () => ({
      agentId: 'a.builder', member: 'lead',
      binding: { bindingRef: 'binding', bindingRevision: 1, configuration: { harness: 'claude', model: 'group/work', schemaVersion: 2, intentDigest: 'digest' } },
      operation: null, cleanupPending: false,
      cell: { revision: 2, intentMatches: true },
    }) } });
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(start).toHaveBeenCalledExactlyOnceWith('a.builder', { member: 'lead', harness: 'claude' });
    expect(drafts.creation?.problems).toContain('启动未受理。');
    expect(shell.toast).not.toHaveBeenCalledWith(expect.stringContaining('正在启动'));
  });

  it.each([true, false])('reports the original directory readback after create (%s)', async listed => {
    const verifyCreatedListing = vi.fn(async () => listed);
    const ports: AgentEditPorts = { create: vi.fn(async () => ({ agentId: 'a.ops', actor: 'ops', uri: 'agent:me:dev:a.ops' })) };
    const { result, drafts } = harness({ mode: { kind: 'create' }, ports, verifyCreatedListing });
    act(() => result.current.actions.onName?.('Ops'));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(verifyCreatedListing).toHaveBeenCalledWith('a.ops', 'agent:me:dev:a.ops');
    expect(ports.create).toHaveBeenCalledTimes(1);
    expect(drafts.creation?.problems.some(text => text.includes('原组织名录'))).toBe(!listed);
  });

  it('reports an avatar failure after create through the same edit-page path', async () => {
    const ports: AgentEditPorts = { create: vi.fn(async () => ({ agentId: 'a.ops', actor: 'ops' })) };
    const { result, shell, drafts } = harness({
      mode: { kind: 'create' },
      ports,
      saveCreatedAvatar: async () => '头像没有保存。',
    });
    act(() => result.current.actions.onName?.('Ops'));
    await act(async () => { result.current.actions.onCreate?.(); });
    expect(shell.navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: 'a.ops', focusTitle: true });
    expect(drafts.creation?.problems).toContain('头像没有保存。');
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
    expect(first.result.current.model.publish.state).toBe('unknown');
    expect(first.shell.notify).not.toHaveBeenCalled();
    first.result.current.actions.onOpenContacts?.();
    expect(onOpenContacts).toHaveBeenCalled();
    expect(first.result.current.model.creating).toBe(false);
    expect(first.result.current.model.basics.displayName).toBe('Ops');

    const second = harness({ mode: { kind: 'create' }, ports: { create: vi.fn(unknown) } });
    act(() => second.result.current.actions.onName?.('Ops'));
    await act(async () => { second.result.current.actions.onCreate?.(); });
    expect(second.result.current.actions.onOpenContacts).toBeUndefined();
  });

  it('retains an unknown create on return from contacts and allows an explicit retry or discard', async () => {
    const drafts = createAgentDraftStore();
    const create = vi.fn().mockRejectedValue(new AgentRequestError('TRANSPORT_FAILED', 'socket closed', 'unknown'));
    const input = { mode: { kind: 'create' } as const, ports: { create }, drafts };
    const first = harness(input);
    act(() => {
      first.result.current.actions.onName?.('Ops');
      first.result.current.actions.onCwd?.('/work');
    });
    await act(async () => { first.result.current.actions.onCreate?.(); });
    expect(first.result.current.actions.onCreate).toBeUndefined();
    first.unmount();

    const returned = harness(input);
    expect(returned.result.current.model.publish.state).toBe('unknown');
    expect(create).toHaveBeenCalledTimes(1);
    await act(async () => { returned.result.current.actions.onRetryCreate?.(); });
    expect(create.mock.calls).toEqual([[{ name: 'Ops', cwd: '/work' }], [{ name: 'Ops', cwd: '/work' }]]);
    act(() => returned.result.current.actions.onDiscard?.());
    expect(returned.result.current.model.publish.state).toBe('idle');
    expect(returned.result.current.model.basics.displayName).toBe('');
    expect(returned.result.current.actions.onRetryCreate).toBeUndefined();
    expect(create).toHaveBeenCalledTimes(2);
    returned.unmount();
    expect(harness(input).result.current.model.basics.displayName).toBe('');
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

  it('shares member status with launch while admitting the picker independently', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const allowed = createAgentPorts(connection);
    expect(allowed.model.readMember).toBeDefined();
    expect(allowed.panel.readMember).toBe(allowed.model.readMember);
    const choices = await allowed.model.readModelChoices?.('pi', new AbortController().signal);
    expect(choices?.models.map((entry) => entry.id)).toContain('example/demo');
    const methodAccess = (method: string) => method === 'user.provider.models'
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true };
    const refused = createAgentPorts({ client: connection.client, methodAccess });
    expect(refused.model.readModelChoices).toBeUndefined();
    expect(refused.panel.readMember).toBeDefined();
    expect(refused.panel.readMember).toBe(refused.model.readMember);
  });

  it('carries the daemon reason and the partial flag from the contract to the picker port', async () => {
    const failing = await connectContractMock({ scenario: 'success', cases: { 'user.provider.models': 'unavailable' } });
    const refusal = await createAgentPorts(failing.connection).model.readModelChoices?.('codex', new AbortController().signal)
      .then(() => null, (error: unknown) => error);
    expect(refusal).toBeInstanceOf(DomainError);
    expect(refusal).toMatchObject({ code: 'SERVICE_UNAVAILABLE', data: { reason: 'gateway-timeout' } });
    expect(describeCatalogFailure(refusal)).toBe('模型网关未及时响应（gateway-timeout）');
    const partial = await connectContractMock({ scenario: 'success', cases: { 'user.provider.models': 'partial' } });
    const result = await createAgentPorts(partial.connection).model.readModelChoices?.('pi', new AbortController().signal);
    expect(result?.partial).toBe(true);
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

it('lets the owner edit a stopped local Agent directory and only saves it when starting', async () => {
  const cell = cellAt(1);
  let row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const start = vi.fn(async (_name: string, options?: { readonly cwd?: string | null }) => {
    row = { ...row, cwd: options?.cwd ?? row.cwd };
    return { accepted: true, running: false, warnings: [] };
  });
  const cellUpdate = vi.fn();
  const { result } = harness({
    sessionIdentity: 'alice',
    modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cell), cellUpdate, list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  expect(result.current.model.run.cwd).toBe('/work/old');
  expect(result.current.model.run.cwdEditable).toBe(true);
  expect(result.current.actions.onCwd).toBeDefined();

  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  expect(result.current.model.review).toMatchObject({ kind: 'diff' });
  expect(result.current.model.review?.kind === 'diff'
    && result.current.model.review.groups.flatMap((group) => group.lines)).toContainEqual({ label: '工作目录', value: '/work/old → /work/new' });
  expect(result.current.model.review?.kind === 'diff'
    && result.current.model.review.groups.flatMap((group) => group.lines)).toContainEqual({ label: '启动方式', value: '恢复现有会话 · session-1' });
  expect(result.current.actions.onPublishAndStart).toBeDefined();
  expect(result.current.actions.onPublish).toBeUndefined();

  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  expect(start).toHaveBeenCalledWith('a.lead', {
    cwd: '/work/new', member: 'lead', harness: 'claude', sessionRef: 'session-1', expectedCwd: '/work/old', expectedStopped: true,
  });
  expect(cellUpdate).not.toHaveBeenCalled();
});

it('carries the explicitly selected retained session into a changed directory start', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(start).toHaveBeenCalled());
  expect(start).toHaveBeenCalledWith('a.lead', {
    cwd: '/work/new', member: 'lead', harness: 'claude', sessionRef: 'session-1', expectedCwd: '/work/old', expectedStopped: true,
  });
});

it('does not reuse the parent Agent session for another selected entry member', async () => {
  let row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const cell = {
    ...cellAt(1, { 'cell.entry': 'other', 'cell.members': { lead: { kind: 'claude' }, other: { kind: 'claude' } } }),
    members: [{ ref: 'lead', role: 'harness' }, { ref: 'other', role: 'harness' }],
  };
  const readMember = vi.fn(async ({ member }: { readonly member: string }) => ({
    agentId: 'a.lead', member,
    binding: {
      bindingRef: 'binding-1', bindingRevision: 1,
      configuration: { harness: 'claude' as const, model: 'test/model', intentDigest: 'digest', schemaVersion: 2 as const },
    }, operation: null,
    cell: { revision: 1, intentMatches: true }, cleanupPending: false,
  }));
  const start = vi.fn(async (_name: string, options?: { readonly cwd?: string | null }) => {
    row = { ...row, cwd: options?.cwd ?? row.cwd };
    return { accepted: true, running: false, warnings: [] };
  });
  const { result, shell } = harness({
    sessionIdentity: 'alice', modelPorts: { readMember },
    ports: { cellGet: async () => got(cell), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  expect(result.current.actions.onPublishAndStart).toBeDefined();
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await new Promise((resolve) => setTimeout(resolve, 200));
  if (start.mock.calls.length === 0) throw new Error(JSON.stringify(shell.notify.mock.calls));
  expect(start).toHaveBeenCalledWith('a.lead', expect.not.objectContaining({ sessionRef: expect.anything() }));
  expect(start).toHaveBeenCalledWith('a.lead', expect.objectContaining({ member: 'other', cwd: '/work/new' }));
});

it('invalidates the start when the confirmed host changes', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let listCalls = 0;
  const list = vi.fn(async () => {
    listCalls += 1;
    return listCalls >= 3 ? [{ ...row, host: 'other-device' }] : [row];
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(start).not.toHaveBeenCalled();
  expect(result.current.model.run.observedCwd).toBe('/work/old');
});

it('invalidates the start when the confirmed Agent incarnation changes', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: 100, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let listCalls = 0;
  const list = vi.fn(async () => {
    listCalls += 1;
    return listCalls >= 3 ? [{ ...row, createdAtMs: 200 }] : [row];
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(start).not.toHaveBeenCalled();
  expect(result.current.model.run.observedCwd).toBe('/work/old');
});

it('drops an asynchronous start result after the edit page unmounts', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let resolveStart: ((value: { accepted: boolean; running: boolean; warnings: readonly string[] }) => void) | undefined;
  const start = vi.fn(() => new Promise<{ accepted: boolean; running: boolean; warnings: readonly string[] }>((resolve) => {
    resolveStart = resolve;
  }));
  const { result, shell, unmount } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(start).toHaveBeenCalled());
  unmount();
  resolveStart?.({ accepted: true, running: false, warnings: [] });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(shell.navigate).not.toHaveBeenCalled();
  expect(shell.toast).not.toHaveBeenCalledWith('工作目录已保存，Agent 已受理启动。');
});

it('drops a pending first directory list after the edit page unmounts', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let calls = 0;
  let resolvePending: ((rows: readonly AgentDirectoryRow[]) => void) | undefined;
  const list = vi.fn(async () => {
    calls += 1;
    if (calls === 1) return [row];
    return await new Promise<readonly AgentDirectoryRow[]>((resolve) => { resolvePending = resolve; });
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result, shell, drafts, unmount } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  unmount();
  resolvePending?.([row]);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).not.toHaveBeenCalled();
  expect(drafts.get(draftKey('a.lead', 'alice'))).toBeDefined();
});

it('releases the busy state when the first directory list returns after a session switch', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let calls = 0;
  let resolvePending: ((rows: readonly AgentDirectoryRow[]) => void) | undefined;
  const list = vi.fn(async () => {
    calls += 1;
    if (calls === 1) return [row];
    return await new Promise<readonly AgentDirectoryRow[]>((resolve) => { resolvePending = resolve; });
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result, shell, drafts, input, rerender } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  await act(async () => { rerender({ ...input, sessionIdentity: 'bob' }); });
  resolvePending?.([row]);
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(result.current.actions.onPublishAndStart).toBeDefined();
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).not.toHaveBeenCalled();
  expect(drafts.get(draftKey('a.lead', 'alice'))).toBeDefined();
});

it.each(['session switch', 'ports switch'] as const)('drops a pending confirmation list after a %s', async (switchKind) => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  let calls = 0;
  let resolvePending: ((rows: readonly AgentDirectoryRow[]) => void) | undefined;
  const list = vi.fn(async () => {
    calls += 1;
    if (calls < 3) return [row];
    return await new Promise<readonly AgentDirectoryRow[]>((resolve) => { resolvePending = resolve; });
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result, shell, drafts, input, rerender } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
  if (switchKind === 'session switch') {
    await act(async () => { rerender({ ...input, sessionIdentity: 'bob' }); });
  } else {
    await act(async () => {
      rerender({ ...input, ports: { ...input.ports!, list: vi.fn(async () => [row]) } });
    });
  }
  resolvePending?.([row]);
  await new Promise((resolve) => setTimeout(resolve, 0));
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(result.current.actions.onPublishAndStart).toBeDefined();
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).not.toHaveBeenCalled();
  expect(drafts.get(draftKey('a.lead', 'alice'))).toBeDefined();
});

it('drops a pending confirmation list after the actor and route switch', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    createdAtMs: null,
    homeMtimeMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const replacement: AgentDirectoryRow = {
    ...row, actor: 'other', agentId: 'a.other', uri: 'agent:owner:device:other', displayName: 'Other',
  };
  let calls = 0;
  let resolvePending: ((rows: readonly AgentDirectoryRow[]) => void) | undefined;
  const list = vi.fn(async () => {
    calls += 1;
    if (calls < 3) return [row];
    return await new Promise<readonly AgentDirectoryRow[]>((resolve) => { resolvePending = resolve; });
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result, shell, drafts, input, rerender } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
  const replacementPorts = {
    ...input.ports!,
    cellGet: async () => got(cellAt(1)),
    list: vi.fn(async () => [replacement]),
  };
  await act(async () => {
    rerender({ ...input, mode: { kind: 'edit', agentId: 'a.other' }, ports: replacementPorts });
  });
  await waitFor(() => expect(replacementPorts.list).toHaveBeenCalled());
  resolvePending?.([row]);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).not.toHaveBeenCalled();
  expect(drafts.get(draftKey('a.lead', 'alice'))).toBeDefined();
});

it('releases the busy state when prepareLaunch returns after a session switch', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const readyStatus = {
    agentId: 'a.lead', member: 'lead',
    binding: {
      bindingRef: 'binding-1', bindingRevision: 1,
      configuration: { harness: 'claude' as const, model: 'test/model', intentDigest: 'digest', schemaVersion: 2 as const },
    },
    operation: null, cell: { revision: 1, intentMatches: true }, cleanupPending: false,
  };
  let resolveRead: ((status: typeof readyStatus) => void) | undefined;
  const readMember = vi.fn(() => new Promise<typeof readyStatus>((resolve) => { resolveRead = resolve; }));
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result, shell, drafts, input, rerender } = harness({
    sessionIdentity: 'alice', modelPorts: { readMember },
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(readMember).toHaveBeenCalled());
  await act(async () => { rerender({ ...input, sessionIdentity: 'bob' }); });
  resolveRead?.(readyStatus);
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(result.current.actions.onPublishAndStart).toBeDefined();
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).not.toHaveBeenCalled();
  expect(drafts.get(draftKey('a.lead', 'alice'))).toBeDefined();
});

it('uses the daemon Pi binding and explicit approval instead of row harness hints', async () => {
  const cell = cellAt(1, { 'cell.members': { lead: { kind: 'pi' } } });
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'pi', model: 'model', harness: 'pi', preferredHarness: 'codex',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts('a.lead', 'pi'),
    ports: { cellGet: async () => got(cell), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.directoryDialog?.open).toBe(true));
  await act(async () => { result.current.directoryDialog?.onConfirm?.(); });
  await waitFor(() => expect(start).toHaveBeenCalled());
  expect(start).toHaveBeenCalledWith('a.lead', {
    cwd: '/work/new', member: 'lead', harness: 'pi', approve: true, expectedCwd: '/work/old', expectedStopped: true,
  });
});

it('labels a retained session when the directory hides its session identifier', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, lastActiveAtMs: null,
  };
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  expect(result.current.model.review?.kind === 'diff'
    && result.current.model.review.groups.flatMap((group) => group.lines)).toContainEqual({ label: '启动方式', value: '恢复保留会话 · 启动时由 daemon 核实' });
});

it('keeps the cwd draft when Pi approval is cancelled', async () => {
  const cell = cellAt(1, { 'cell.members': { lead: { kind: 'pi' } } });
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'pi', model: 'model', harness: 'pi', preferredHarness: 'codex',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts('a.lead', 'pi'),
    ports: { cellGet: async () => got(cell), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  act(() => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.directoryDialog?.open).toBe(true));
  await act(async () => { result.current.directoryDialog?.onCancel?.(); });
  expect(start).not.toHaveBeenCalled();
  expect(result.current.model.run.cwd).toBe('/work/new');
  expect(result.current.model.review).toMatchObject({ kind: 'diff' });
});

it('keeps a start draft and reconciles directory/runtime after an unknown result', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => { throw new AgentRequestError('DOMAIN_COMMAND_TIMEOUT', 'timeout', 'unknown'); });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(result.current.model.run.cwd).toBe('/work/new');
  expect(result.current.model.run.observedCwd).toBe('/work/old');
  expect(result.current.model.run.observedCellRevision).toBe(1);
  expect(result.current.model.review).toMatchObject({ kind: 'diff' });
  await act(async () => { result.current.actions.onRefresh(); });
  expect(result.current.model.publish.state).toBe('unknown');
  expect(result.current.model.run.cwd).toBe('/work/new');
  expect(result.current.model.publish.message).toContain('目录回读为 /work/old');
});

it('keeps the draft and readback state when session restoration fails', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const start = vi.fn(async () => {
    throw new AgentRequestError('RESUME_SESSION_NOT_FOUND', 'restore failed', 'dispatched', {
      restoreError: { code: 'RESUME_AGENT_RESTORE_FAILED', message: 'session unavailable' },
    });
  });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  expect(result.current.model.review?.kind === 'diff'
    && result.current.model.review.groups.flatMap((group) => group.lines)).toContainEqual({ label: '启动方式', value: '恢复现有会话 · session-1' });
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(result.current.model.publish.message).toContain('启动结果待核实');
  expect(result.current.model.run.cwd).toBe('/work/new');
  expect(result.current.model.run.observedCwd).toBe('/work/old');
  expect(result.current.model.run.observedCellRevision).toBe(1);
});

it('reports confirmed restoration of the original directory separately', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const start = vi.fn(async () => { throw new AgentRequestError('RESUME_SESSION_NOT_FOUND', 'restore failed', 'dispatched'); });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(result.current.model.publish.message).toContain('会话恢复失败，已恢复原目录');
});

it('does not claim restoration when the readback agent is still running', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  let observed = row;
  const start = vi.fn(async () => {
    observed = { ...row, runState: { runtime: 'online' as const }, cwd: '/work/old' };
    throw new AgentRequestError('RESUME_SESSION_NOT_FOUND', 'restore failed', 'dispatched');
  });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [observed], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(result.current.model.publish.message).toContain('启动结果待核实');
  expect(result.current.model.publish.message).not.toContain('已恢复原目录');
});

it('reports an ordinary start failure with the daemon readback state', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => { throw new AgentRequestError('AGENT_ERROR', 'failed', 'dispatched'); });
  const shell = fakeShell();
  const { result } = harness({
    sessionIdentity: 'alice', shell, modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(shell.notify).toHaveBeenCalled());
  expect(result.current.model.publish.state).toBe('unknown');
  expect(result.current.model.review).toMatchObject({ kind: 'diff' });
  expect(shell.notify.mock.calls.at(-1)?.[0].text).toContain('当前运行状态：已停止');
});

it('does not claim a preserved session when daemon readback reports a replacement session', async () => {
  let row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true as const, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  const start = vi.fn(async () => {
    row = { ...row, cwd: '/work/new', hasLastSessionId: false as const, runState: { runtime: 'offline' as const } };
    return { accepted: true, running: false, warnings: [] };
  });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(start).toHaveBeenCalledWith('a.lead', {
    cwd: '/work/new', member: 'lead', harness: 'claude', sessionRef: 'session-1', expectedCwd: '/work/old', expectedStopped: true,
  });
  expect(result.current.model.publish.message).toContain('已有会话未能保留');
  expect(result.current.model.review).toMatchObject({ kind: 'diff' });
});

it('reports an accepted start failure with the saved new directory', async () => {
  let row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => {
    row = { ...row, cwd: '/work/new', startupFailure: { operationId: 'op-1', message: 'daemon failed' } };
    return { accepted: true, running: false, warnings: [] };
  });
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('unknown'));
  expect(result.current.model.run.cwd).toBe('/work/new');
  expect(result.current.model.run.observedCwd).toBe('/work/new');
  expect(result.current.model.run.observedCellRevision).toBe(1);
  expect(result.current.model.publish.message).toContain('daemon failed');
});

it('stops before start when the preserved session disappears during approval', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  let listCalls = 0;
  const list = vi.fn(async () => {
    listCalls += 1;
    return listCalls >= 3 ? [{ ...row, hasLastSessionId: null, sessionRef: undefined }] : [row];
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(start).not.toHaveBeenCalled();
  expect(result.current.model.run.sessionRef).toBe(null);
  expect(result.current.model.run.observedCwd).toBe('/work/old');
});

it('stops before start when the preserved-session marker changes during confirmation', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: 'claude', model: 'model', harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, sessionRef: 'session-1', lastActiveAtMs: null,
  };
  let listCalls = 0;
  const list = vi.fn(async () => {
    listCalls += 1;
    return listCalls >= 3 ? [{ ...row, hasLastSessionId: null }] : [row];
  });
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const { result } = harness({
    sessionIdentity: 'alice', modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list, start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  await waitFor(() => expect(result.current.model.publish.state).toBe('idle'));
  expect(start).not.toHaveBeenCalled();
  expect(result.current.model.run.sessionRef).toBe('session-1');
  expect(result.current.model.run.observedCwd).toBe('/work/old');
});

it('keeps a stopped Agent directory read-only for another account', async () => {
  const row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: null, preferredHarness: null,
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const { result } = harness({
    sessionIdentity: 'bob',
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  expect(result.current.model.run.cwdEditable).toBe(false);
  expect(result.current.actions.onCwd).toBeUndefined();
});

it.each<[string, Partial<AgentDirectoryRow>]>([
  ['a deleting Agent', { deleting: true }],
  ['an Agent without a confirmed host', { host: '未提供' }],
])('hides the cwd for %s', async (_label, changes) => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: null, preferredHarness: null,
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/secret',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null, ...changes,
  };
  const { result } = harness({
    sessionIdentity: 'alice',
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  expect(result.current.model.run.cwdVisible).toBe(false);
  expect(result.current.model.run.cwd).toBe('/work/secret');
  expect(result.current.actions.onCwd).toBeUndefined();
});

it('does not expose the cwd input while the owned Agent is running', async () => {
  const row: AgentDirectoryRow = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: null, preferredHarness: null,
    capabilities: [], runState: { runtime: 'online' as const }, cwd: '/work/running',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: true, lastActiveAtMs: null,
  };
  const { result } = harness({
    sessionIdentity: 'alice',
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  expect(result.current.model.run.cwdVisible).toBe(true);
  expect(result.current.model.run.cwdEditable).toBe(false);
  expect(result.current.actions.onCwd).toBeUndefined();
});

it('refuses an invalid directory without dispatching agent.start', async () => {
  const row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: null, preferredHarness: null,
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const shell = fakeShell();
  const { result } = harness({
    sessionIdentity: 'alice', shell,
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('relative/path'));
  act(() => result.current.actions.onReview?.());
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  expect(start).not.toHaveBeenCalled();
  expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: '工作目录必须是非空的绝对路径。' });
});

it('invalidates the directory draft when the saved Agent changes before confirmation', async () => {
  let row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const start = vi.fn(async () => ({ accepted: true, running: false, warnings: [] }));
  const shell = fakeShell();
  const { result, drafts } = harness({
    sessionIdentity: 'alice', shell,
    modelPorts: launchModelPorts(),
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row], start },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  act(() => result.current.actions.onReview?.());
  row = { ...row, cwd: '/work/external' };
  await act(async () => { result.current.actions.onPublishAndStart?.(); });
  expect(start).not.toHaveBeenCalled();
  expect(drafts.get('agent:a.lead')).toBeUndefined();
  expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: 'Agent 状态或工作目录已变化，草稿已作废，请重新打开后再试。' });
});

it('restores the saved directory when the edit draft is discarded', async () => {
  const row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const { result, shell } = harness({
    sessionIdentity: 'alice',
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  expect(result.current.model.run.cwd).toBe('/work/new');
  act(() => result.current.actions.onDiscard?.());
  expect(result.current.model.run.cwd).toBe('/work/old');
  expect(shell.toast).toHaveBeenCalledWith('已放弃改动');
});

it('uses the latest directory as the abandon baseline after an external update', async () => {
  let row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'offline' as const, noProcess: true as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const list = vi.fn(async () => [row]);
  const { result } = harness({
    sessionIdentity: 'alice',
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onCwd?.('/work/new'));
  row = { ...row, cwd: '/work/latest' };
  act(() => result.current.actions.onDiscard?.());
  await waitFor(() => expect(result.current.model.run.cwd).toBe('/work/latest'));
  expect(result.current.model.run.observedCwd).toBe('/work/latest');
});

it('drops a stored directory draft when the Agent is running again', async () => {
  const row = {
    actor: 'lead', agentId: 'a.lead', uri: 'agent:owner:device:lead', displayName: 'Lead', owner: 'alice',
    host: 'this-device', provider: null, model: null, harness: 'claude', preferredHarness: 'claude',
    capabilities: [], runState: { runtime: 'online' as const }, cwd: '/work/old',
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null,
  };
  const drafts = createAgentDraftStore();
  drafts.set(draftKey('a.lead', 'alice'), {
    base: cellAt(1), draft: draftFromCell(cellAt(1)), displayName: 'Lead', cwd: '/work/new', baseCwd: '/work/old',
    startAfterCreate: false, tab: 'run',
  });
  const { result } = harness({
    sessionIdentity: 'alice', drafts,
    ports: { cellGet: async () => got(cellAt(1)), cellUpdate: vi.fn(), list: async () => [row] },
  });
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  expect(result.current.model.run.cwd).toBe('/work/old');
  expect(result.current.model.run.cwdEditable).toBe(false);
});
