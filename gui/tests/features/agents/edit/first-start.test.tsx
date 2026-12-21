import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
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

async function setup(overrides: Partial<AgentDirectoryRow> = {}, harness = 'codex') {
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
  const online = { ...row, runState: { runtime: 'online' as const } };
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
  const view = renderHook(useAgentEditController, { initialProps: input });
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
  return { ...view, input, row, online, list, cellGet, configureMember, readMember, start, shell, launch };
}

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
    expect(start).toHaveBeenCalledExactlyOnceWith(agentId, { harness: 'codex', mode: 'headless' });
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

  it.each([{ main: false }, { preferredHarness: 'pi' }, { runState: { runtime: 'online' as const } }])(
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
        harness: 'pi', mode: 'headless', model: 'group/other', schemaVersion: 2, intentDigest: 'other',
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
