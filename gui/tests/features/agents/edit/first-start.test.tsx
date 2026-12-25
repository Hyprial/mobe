import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createConnectedGuiCapabilities } from '../../../../src/app/capabilities';
import { agentsModule } from '../../../../src/app/routes/agents';
import { NotificationsProvider } from '../../../../src/components/notifications';
import { connectContractMock } from '../../../../src/dev/contract-mock';
import { useSharedConnectedChat } from '../../../../src/features/chat';
import type { ChatRoute } from '../../../../src/state/routes';
import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import { AgentRequestError, type AgentStartOutcome } from '../../../../src/features/agents/impl/api/agent-writes';
import type { AgentModelConfigureRequest, AgentModelStatus } from '../../../../src/features/agents/impl/api/model-binding';
import { AgentEditView } from '../../../../src/features/agents/impl/edit/AgentEditView';
import { createAgentDraftStore } from '../../../../src/features/agents/impl/edit/draft-store';
import { useAgentEditController, type AgentEditControllerInput } from '../../../../src/features/agents/impl/edit/use-agent-edit-controller';

const agentId = 'a.main';
const uri = 'agent:alice:node:desk';
const unbound: AgentModelStatus = {
  agentId, member: uri, binding: null, operation: null, cleanupPending: false, cell: { revision: 4, intentMatches: null },
};

const NOT_WOKEN = 'This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: '
  + 'type in the terminal. To receive messages automatically, run it in the background.';
const notWokenNotice = (name: string) => ({
  tone: 'warning', text: name + ' 在终端里用 Magpie 模型，新消息不会自动叫醒它，需要在终端里输入；要自动收消息，请用后台方式。',
});

function fixture(overrides: Partial<AgentDirectoryRow> = {}, harness = 'codex') {
  const row: AgentDirectoryRow = {
    actor: 'desk', displayName: '我的助手', agentId, uri, main: true, owner: 'alice', host: 'node', preferredHarness: null,
    harness: null, model: null, provider: null, capabilities: [], cwd: '/work', runState: { runtime: 'unknown' },
    createdAtMs: 1, homeMtimeMs: null, hasLastSessionId: null, lastActiveAtMs: null, ...overrides,
  };
  let status = unbound;
  const readMember = vi.fn(async () => status);
  const configureMember = vi.fn(async (request: AgentModelConfigureRequest) => {
    status = {
      ...unbound, cell: { revision: 5, intentMatches: true },
      binding: { bindingRef: 'bound', bindingRevision: 1, configuration: { ...request.configuration, schemaVersion: 2, intentDigest: 'digest' } },
      operation: {
        phase: 'finalized', operationId: request.operationId, expectedCellRevision: 4,
        expectedBindingRevision: 0, resultBindingRevision: 1,
      },
    };
    return status;
  });
  const cellGet = vi.fn(async () => ({
    ok: true, snapshot: null,
    cell: {
      cellId: 'c.main', revision: status.cell.revision, members: [{ ref: uri, role: 'harness' }],
      params: { 'cell.members': { [uri]: status.binding ? { kind: harness, model: 'group/one' } : {} } },
    },
  } as AgentCellGetResult));
  const online = { ...row, runState: { runtime: 'online' as const, summaryState: 'normal' as const } };
  const list = vi.fn(async () => [row]);
  const start = vi.fn(async (): Promise<AgentStartOutcome> => {
    list.mockResolvedValue([online]);
    return { accepted: true, running: true, warnings: [] };
  });
  const shell = { toast: vi.fn(), navigate: vi.fn(), notify: vi.fn() };
  const input: AgentEditControllerInput = {
    mode: { kind: 'edit', agentId }, ports: { list, start, cellGet, cellUpdate: vi.fn() },
    modelPorts: { readMember, configureMember }, drafts: createAgentDraftStore(),
    ownerName: 'alice', avatar: { look: null, image: null }, shell,
  };
  return { input, row, online, list, cellGet, configureMember, readMember, start, shell };
}

async function setup(overrides: Partial<AgentDirectoryRow> = {}, harness = 'codex') {
  const world = fixture(overrides, harness);
  const view = renderHook(useAgentEditController, { initialProps: world.input });
  const { result } = view;
  await waitFor(() => expect(result.current.model.status).toBe('ready'));
  act(() => result.current.actions.onOpenMember?.(uri));
  await waitFor(() => expect(result.current.actions.onSetModel).toBeDefined());
  act(() => {
    result.current.actions.onSetHarnessKind?.(uri, harness);
    result.current.actions.onSetModel?.(uri, 'group/one');
    result.current.actions.onReview?.();
  });
  expect(result.current.model.review?.kind).toBe('diff');
  const launch = async () => {
    const submit = result.current.actions.onPublishAndStart;
    expect(submit).toBeDefined();
    await act(async () => { submit?.(); submit?.(); });
  };
  return { ...view, ...world, launch };
}

async function editRoute(harness: 'codex' | 'pi' = 'codex') {
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
  const world = fixture({}, harness);
  const { connection } = await connectContractMock({ scenario: 'success' });
  const capabilities = createConnectedGuiCapabilities(connection);
  const chat = renderHook(() => useSharedConnectedChat(capabilities)).result.current!;
  const readModelChoices = vi.fn(async () => ({
    models: [{ kind: 'model' as const, id: 'group/one', name: 'one', provider: 'group', label: 'Group' }],
  }));
  const ports = { agents: {
    edit: world.input.ports, drafts: world.input.drafts, panel: {},
    model: { ...world.input.modelPorts, readModelChoices },
  } };
  const edit = agentsModule.pages!['agent-edit']!;
  const lastChat: ChatRoute = { page: 'chat', targetUri: uri, draftId: chat.tabDrafts.create(uri) };
  const dispatch = vi.fn();
  const page = (identity: string, previous = lastChat) => (
    <NotificationsProvider dispatch={dispatch}>
      {edit({
        route: { page: 'agent-edit', agentId, tab: 'run' },
        state: { sessionIdentity: identity }, capabilities, ports, authenticated: true, canCall: () => true,
        shell: { ...world.shell, lastChat: previous }, dispatch,
      } as unknown as Parameters<typeof edit>[0])}
    </NotificationsProvider>
  );
  const view = render(page('alice'));
  fireEvent.click(await screen.findByRole('button', { name: /默认 harness.*入口/ }));
  fireEvent.click(await screen.findByText('选择 harness'));
  fireEvent.click(await screen.findByText(harness === 'pi' ? 'Pi' : 'Codex'));
  fireEvent.click(screen.getByRole('button', { name: '选择模型' }));
  const allow = await screen.findByRole('button', { name: '允许并读取模型' });
  expect(readModelChoices).not.toHaveBeenCalled();
  fireEvent.click(allow);
  fireEvent.click(await screen.findByText('group/one'));
  expect(readModelChoices).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '完成' }));
  fireEvent.click(screen.getByRole('button', { name: '检查并发布' }));
  const save = () => fireEvent.click(screen.getByRole('button', { name: '保存并启动' }));
  return { ...world, ...view, save, page, lastChat, chat };
}

describe('主 Agent 的原会话', () => {
  it('opens the original unsent tab instead of the default conversation', async () => {
    const { save, lastChat, shell } = await editRoute();
    save();
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledExactlyOnceWith(lastChat));
  });

  it.each([uri, 'agent:alice:node:other'])('restores a known conversation only if it belongs to this Agent (%s)', async peer => {
    const { save, chat, page, rerender, shell } = await editRoute();
    const session = { documentId: 'c.history', conversationId: 'dc.send', lastMessageAtMs: 7, peer };
    vi.spyOn(chat, 'getSnapshot').mockReturnValue({ ...chat.getSnapshot(), sessions: [session] });
    rerender(page('alice', { page: 'chat', conversationId: session.documentId, focusMessageId: 'm.old' }));
    save();
    const expected = peer === uri ? { page: 'chat', conversationId: session.documentId } : { page: 'chat', targetUri: uri };
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledExactlyOnceWith(expected));
  });

  it('does not carry a draft to another peer', async () => {
    const { save, lastChat, page, rerender, shell } = await editRoute();
    rerender(page('alice', { ...lastChat, targetUri: 'agent:alice:node:other' }));
    save();
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', targetUri: uri }));
  });

  it('invalidates the open Pi approval after an account change with the same client and agent ID', async () => {
    const { save, rerender, page, start, shell } = await editRoute('pi');
    save();
    const approve = await screen.findByRole('button', { name: '允许并启动' });
    rerender(page('bob'));
    await act(async () => { fireEvent.click(approve); });
    expect(screen.queryByRole('button', { name: '允许并启动' })).toBeNull();
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });

  it('does not offer another account the previous pending model write', async () => {
    const { save, rerender, page, configureMember, start, shell, cellGet } = await editRoute();
    let finish!: (value: AgentModelStatus) => void;
    configureMember.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    save();
    await waitFor(() => expect(configureMember).toHaveBeenCalledTimes(1));
    const readsBeforeSwitch = cellGet.mock.calls.length;
    rerender(page('bob'));
    await waitFor(() => expect(cellGet).toHaveBeenCalledTimes(readsBeforeSwitch + 1));
    await act(async () => { finish(unbound); });
    expect(cellGet).toHaveBeenCalledTimes(readsBeforeSwitch + 1);
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('发布结果未知')).toBeNull();
    expect(screen.getByRole('button', { name: '检查并发布' })).toBeEnabled();
    expect(start).not.toHaveBeenCalled();
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it('ignores late startup confirmation for the previous account', async () => {
    const { save, rerender, page, start, shell, list, online } = await editRoute();
    let finish!: (outcome: AgentStartOutcome) => void;
    start.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    save();
    await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
    rerender(page('bob'));
    list.mockResolvedValue([online]);
    await act(async () => { finish({ accepted: true, running: true, warnings: [] }); });
    expect(shell.toast).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });
});

describe('主 Agent 首次保存并启动', () => {
  it('offers a choice, saves once, starts once and returns to the same chat after readback', async () => {
    const { result, configureMember, start, shell, launch } = await setup();
    render(<AgentEditView {...result.current} />);
    expect(screen.getByRole('button', { name: '保存并启动' })).toBeEnabled();
    expect(screen.getByText('默认 harness 的模型')).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(uri))).toBeNull();
    expect(screen.getByText(/草稿不会自动发送/)).toBeInTheDocument();
    expect(start).not.toHaveBeenCalled();
    await launch();
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(start).toHaveBeenCalledExactlyOnceWith(agentId, { harness: 'codex' });
    expect(shell.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', targetUri: uri });
    expect(shell.toast).toHaveBeenCalledWith(expect.stringContaining('在线'));
  });

  it('can explicitly save without requesting launch', async () => {
    const { result, configureMember, start, shell } = await setup();
    render(<AgentEditView {...result.current} />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '仅保存' })); });
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });

  it.each([{ main: false }, { preferredHarness: 'pi' }, { runState: { runtime: 'online' as const } },
    { runState: { runtime: 'unknown' as const, starting: true as const } }])(
    'keeps ordinary edits publish-only for %o', async overrides => {
      const { result, start, configureMember } = await setup(overrides);
      expect(result.current.actions.onPublishAndStart).toBeUndefined();
      await act(async () => { result.current.actions.onPublish?.(); });
      expect(configureMember).toHaveBeenCalledTimes(1);
      expect(start).not.toHaveBeenCalled();
    });

  it.each(['dispatched', 'unknown'] as const)('does not launch for an unconfirmed write (%s)', async dispatch => {
    const { configureMember, start, shell, launch } = await setup();
    configureMember.mockRejectedValueOnce(new AgentRequestError('TARGET_NOT_FOUND', 'raw', dispatch));
    await launch();
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('retries a refused start without publishing again or exposing raw text', async () => {
    const { result, configureMember, start, shell, launch } = await setup();
    start.mockRejectedValueOnce(new AgentRequestError('HARNESS_START_FAILED', 'raw detail', 'dispatched'));
    await launch();
    expect(shell.navigate).not.toHaveBeenCalled();
    render(<AgentEditView {...result.current} />);
    expect(screen.getByText(/已保存/)).toBeInTheDocument();
    expect(screen.queryByText(/raw detail/)).toBeNull();
    const retry = screen.getByRole('button', { name: '重试启动' });
    await act(async () => { fireEvent.click(retry); fireEvent.click(retry); });
    expect(start).toHaveBeenCalledTimes(2);
    expect(configureMember).toHaveBeenCalledTimes(1);
    expect(shell.navigate).toHaveBeenCalledTimes(1);
  });

  it.each(['SUBMIT_OUTCOME_UNKNOWN', 'AGENT_LAUNCH_IN_PROGRESS', 'AGENT_ALREADY_RUNNING',
    'LIFECYCLE_OPERATION_TIMEOUT', 'LIFECYCLE_COMPENSATION_TIMEOUT', 'DOMAIN_COMMAND_TIMEOUT'])(
    'checks %s by reading the directory, never repeating start', async code => {
      const { result, configureMember, list, online, start, shell, launch } = await setup();
      start.mockRejectedValueOnce(new AgentRequestError(code, 'private', 'dispatched'));
      await launch();
      expect(shell.navigate).not.toHaveBeenCalled();
      render(<AgentEditView {...result.current} />);
      expect(screen.queryByRole('button', { name: '重试启动' })).toBeNull();
      list.mockResolvedValue([online]);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '核对运行状态' })); });
      expect(shell.navigate).toHaveBeenCalledTimes(1);
      expect(start).toHaveBeenCalledTimes(1);
      expect(configureMember).toHaveBeenCalledTimes(1);
    });

  it('rechecks a bound first start if another tab starts the Agent during save', async () => {
    const { result, list, row, online, start, shell, launch } = await setup();
    list.mockResolvedValue([{ ...row, lastHarness: 'codex', runState: { runtime: 'unknown', starting: true } }]);
    await launch();
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
    expect(result.current.model.firstStart?.state).toBe('check');
    list.mockResolvedValue([online]);
    await act(async () => { result.current.actions.onResumeStart?.(); });
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledTimes(1));
    expect(start).not.toHaveBeenCalled();
  });

  it('rechecks a bound first start without submitting again when online is only inferred', async () => {
    const { result, list, row, online, start, shell, launch } = await setup();
    start.mockImplementationOnce(async () => {
      list.mockResolvedValue([{ ...row, lastHarness: 'codex', runState: { runtime: 'online' } }]);
      return { accepted: true, running: true, warnings: [] };
    });
    await launch();
    expect(shell.navigate).not.toHaveBeenCalled();
    expect(result.current.model.firstStart?.state).toBe('check');
    list.mockResolvedValue([online]);
    await act(async () => { result.current.actions.onResumeStart?.(); });
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledTimes(1));
    expect(start).toHaveBeenCalledTimes(1);
  });

  it('waits for a positive run state when the start was accepted in the background', async () => {
    const { list, row, online, start, shell, launch } = await setup();
    start.mockImplementationOnce(async () => {
      list.mockResolvedValueOnce([row]).mockResolvedValue([online]);
      return { accepted: true, running: false, warnings: [] };
    });
    await launch();
    expect(shell.navigate).not.toHaveBeenCalled();
    await waitFor(() => expect(shell.navigate).toHaveBeenCalledTimes(1));
    expect(start).toHaveBeenCalledTimes(1);
  });

  it('keeps an earlier failure from enabling another retry after an uncertain retry', async () => {
    const { result, list, row, start, launch } = await setup();
    start.mockImplementationOnce(async () => {
      list.mockResolvedValue([{ ...row, startupFailure: { operationId: 'first', message: '启动失败' } }]);
      return { accepted: true, running: false, warnings: [] };
    });
    await launch();
    const retry = result.current.actions.onResumeStart;
    expect(result.current.model.firstStart?.state).toBe('failed');
    start.mockRejectedValueOnce(new AgentRequestError('TRANSPORT_ERROR', 'private', 'unknown'));
    await act(async () => { retry?.(); });
    expect(result.current.model.firstStart?.state).toBe('check');
    await act(async () => { retry?.(); result.current.actions.onResumeStart?.(); });
    expect(result.current.model.firstStart?.state).toBe('check');
    expect(start).toHaveBeenCalledTimes(2);
  });

  it('does not request approval or start a different model on a later read', async () => {
    const { result, readMember, start, launch } = await setup();
    readMember.mockResolvedValueOnce(unbound).mockResolvedValueOnce({
      ...unbound, cell: { revision: 5, intentMatches: true },
      binding: { bindingRef: 'other', bindingRevision: 2, configuration: {
        harness: 'pi', model: 'group/other', schemaVersion: 2, intentDigest: 'other',
      } },
    });
    await launch();
    expect(result.current.directoryDialog).toBeNull();
    expect(result.current.model.firstStart?.state).toBe('changed');
    expect(start).not.toHaveBeenCalled();
  });

  it('does not start after leaving the edit page during the save', async () => {
    const { unmount, configureMember, start, shell, launch } = await setup();
    const configure = configureMember.getMockImplementation()!;
    configureMember.mockImplementationOnce(async request => {
      unmount();
      return configure(request);
    });
    await launch();
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });

  it('does not start a replacement identity or navigate to it', async () => {
    const { list, row, start, shell, launch } = await setup();
    list.mockResolvedValue([{ ...row, uri: 'agent:alice:node:other' }]);
    await launch();
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });

  it('asks before running Pi and aborts if the approved cell changed meanwhile', async () => {
    const { result, cellGet, start, shell, launch } = await setup({}, 'pi');
    await launch();
    expect(result.current.directoryDialog?.title).toContain('允许 Pi');
    expect(start).not.toHaveBeenCalled();
    const latest = await cellGet();
    cellGet.mockResolvedValue({ ...latest, cell: { ...latest.cell, revision: 6 } });
    await act(async () => { result.current.directoryDialog?.onConfirm(); });
    expect(start).not.toHaveBeenCalled();
    expect(shell.navigate).not.toHaveBeenCalled();
  });
});

describe('start warnings of the first start (#2874)', () => {
  const firstStart = async (warnings: readonly string[]) => {
    const { list, online, start, shell, launch } = await setup();
    start.mockImplementationOnce(async () => {
      list.mockResolvedValue([online]);
      return { accepted: true, running: true, warnings };
    });
    await launch();
    expect(shell.navigate).toHaveBeenCalledExactlyOnceWith({ page: 'chat', targetUri: uri });
    expect(shell.toast).toHaveBeenCalledExactlyOnceWith('模型设置已保存，我的助手 已在线。');
    return shell;
  };

  it('says once that new messages do not wake the main Agent', async () => {
    const shell = await firstStart(['other warning', NOT_WOKEN]);
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith(notWokenNotice('我的助手'));
  });

  it('names the main Agent by its actor when it has no display name', async () => {
    const { start, shell, launch } = await setup({ displayName: '' });
    start.mockResolvedValueOnce({ accepted: false, running: false, warnings: [NOT_WOKEN] });
    await launch();
    expect(start).toHaveBeenCalledTimes(1);
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith(notWokenNotice('desk'));
  });

  it('names the main Agent when another Agent is opened before the answer', async () => {
    const { input, start, shell, rerender, launch } = await setup();
    start.mockImplementationOnce(async () => {
      rerender({ ...input, mode: { kind: 'edit', agentId: 'a.other' } });
      return { accepted: true, running: true, warnings: [NOT_WOKEN] };
    });
    await launch();
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith(notWokenNotice('我的助手'));
    expect(shell.navigate).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it.each([[[]], [['other warning']]])('shows only the usual result for %o', async (warnings) => {
    const shell = await firstStart(warnings);
    expect(shell.notify).not.toHaveBeenCalled();
  });
});
