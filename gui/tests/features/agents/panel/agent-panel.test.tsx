/**
 * GUI rework P2 layer 5 (2026-12-09; P2-plan §1.7, §1.8, §5.1): the Agent object panel. The real ports run against the
 * in-browser Contract Mock (rows, library, delete, the expired and name-taken examples); fake ports cover what the
 * examples cannot select: start/stop outcomes, a deleted agent, a list failure, a stale preview and missing ports.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { HttpTransport } from '../../../../src/client';
import type { GeneratedClient } from '../../../../src/client/generated';
import type { AgentCellGetResult, AgentDestroyPreviewResult, AgentLibraryListResult } from '../../../../src/client/generated/types';
import { readTrialEntry } from '../../../../src/features/agents';
import { agentsModule } from '../../../../src/app/routes/agents';
import { connectContractMock, contractExamples, type Selection } from '../../../../src/dev/contract-mock/index';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import { AgentRequestError } from '../../../../src/features/agents/impl/api/agent-writes';
import type { RuntimeActionHandler, RuntimeActionOutcome } from '../../../../src/features/agents/impl/api/contract-gateway';
import { AgentPanelView } from '../../../../src/features/agents/impl/panel/AgentPanelView';
import { PREVIEW_EXPIRED_TEXT } from '../../../../src/features/agents/impl/panel/DeleteAgentDialog';
import { createLibraryPort } from '../../../../src/features/agents/impl/panel/library-api';
import { relativeTime } from '../../../../src/features/agents/impl/panel/agent-panel-view-model';
import {
  EMPTY_NAME_TEXT,
  GONE_TEXT,
  useAgentPanelController,
  type AgentPanelControllerInput,
  type AgentPanelPorts,
} from '../../../../src/features/agents/impl/panel/use-agent-panel-controller';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';
import { createTestAgentsApi } from '../../../unified-backend/agents-test-client';

const validLibraryItem = (contractExamples('agent.library.list').find(row => row.kind === 'success')!.result as unknown as AgentLibraryListResult).items[0]!;

function Panel(props: AgentPanelControllerInput) {
  const { model, actions, deleteDialog } = useAgentPanelController(props);
  return <AgentPanelView agentId={props.agentId} model={model} actions={actions} deleteDialog={deleteDialog} />;
}

function fakeShell() {
  return { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
}

function mount(ports: AgentPanelPorts | undefined, extra: Partial<AgentPanelControllerInput> = {}) {
  const shell = fakeShell();
  const onDeleted = vi.fn();
  const view = render(
    <Panel agentId="worker" ports={ports} shell={shell} avatar={{ look: null, image: null }} onDeleted={onDeleted} {...extra} />,
  );
  return { ...view, shell, onDeleted };
}

async function mockPanelPorts(selection: Selection) {
  const bootstrap = await connectContractMock(selection);
  return createAgentPorts(bootstrap.connection).panel;
}

function row(runtime: 'online' | 'offline' | 'unknown', overrides: Partial<AgentDirectoryRow> = {}): AgentDirectoryRow {
  return {
    actor: 'worker',
    agentId: 'a.worker',
    uri: 'agent:acme:node-1:worker',
    displayName: 'Worker',
    owner: 'acme',
    host: 'node-1',
    provider: null,
    model: null,
    harness: 'claude',
    preferredHarness: null,
    capabilities: [],
    runState: { runtime },
    cwd: '/work/worker',
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
    ...overrides,
  };
}

function cellResult(): AgentCellGetResult {
  return {
    ok: true,
    cell: {
      cellId: 'c.1',
      revision: 3,
      members: [{ ref: 'lead', role: 'harness' }, { ref: 'review', role: 'harness' }, { ref: 'lark', role: 'adapter' }],
      params: {
        'cell.members': { lead: { kind: 'claude' }, review: { kind: 'codex' }, lark: { adapter: 'lark-research' } },
        responsibility: 'Reviews releases.',
      },
    },
    snapshot: null,
  } as AgentCellGetResult;
}

const MODEL = 'test/m1';

const readUnboundLead = async () => ({
  agentId: 'a.worker', member: 'lead', binding: null, operation: null, cleanupPending: false,
  cell: { revision: 3, intentMatches: null },
});

function readBoundMember(member: string, harness: 'claude' | 'codex' | 'pi') {
  return async () => ({
    agentId: 'a.worker', member, operation: null, cleanupPending: false,
    binding: { bindingRef: 'b', bindingRevision: 1, configuration: {
      harness, model: MODEL, schemaVersion: 2 as const, intentDigest: 'd',
    } },
    cell: { revision: 3, intentMatches: true },
  });
}

function launchPorts() {
  const cell = cellResult();
  cell.cell.params['cell.entry'] = 'lead';
  cell.cell.params['cell.members'] = { lead: { kind: 'claude', model: MODEL } };
  return { cellGet: async () => cell, readMember: readBoundMember('lead', 'claude') };
}

function preview(expiresAt: number, operationId = 'op-1'): AgentDestroyPreviewResult {
  return {
    ok: true,
    actor: 'agent:acme:node-1:worker',
    agent: 'worker',
    operationId,
    expiresAt,
    summary: 'Remove this Agent and its home.',
    irreversible: true,
    workspace: { path: '/home/worker', exists: true, files: 1, bytes: 1, unreadableEntries: 0 },
    adapterBindings: [],
    routines: [],
    pendingMessages: 0,
    modelBindingCleanup: { bindings: 2, operations: 1 },
  } as AgentDestroyPreviewResult;
}

describe('Agent panel against the Contract Mock', () => {
  it('only shows an empty library after a complete empty page and opens the bound run settings', async () => {
    const ports = await mockPanelPorts({ scenario: 'success' });
    const onOpenMembers = vi.fn();
    let finish!: () => void;
    const library = vi.fn(() => new Promise<{ items: []; nextCursor: null }>((resolve) => {
      finish = () => resolve({ items: [], nextCursor: null });
    }));
    mount({ ...ports, library }, { onOpenMembers });
    fireEvent.click(await screen.findByRole('tab', { name: '资料库' }));
    expect(screen.getByText('正在读取资料')).toBeTruthy();
    expect(screen.queryByText('暂无资料')).toBeNull();
    expect(screen.queryByRole('button', { name: '运行设置' })).toBeNull();
    await act(async () => finish());
    expect(screen.getByText('暂无资料')).toBeTruthy();
    expect(screen.getByText('请在运行设置中选择资料库。')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '运行设置' }));
    expect(onOpenMembers).toHaveBeenCalledTimes(1);
    expect(library).toHaveBeenCalledWith('worker');
    expect(library).toHaveBeenCalledTimes(1);
  });

  it.each([
    { nextCursor: null },
    { items: null, nextCursor: null },
    { items: [] },
    { items: [], nextCursor: 'another-page' },
    { items: [{ source: 'workspace', title: 'untrusted-title' }], nextCursor: null },
    { items: [{ ...validLibraryItem, id: '' }], nextCursor: null },
    { items: [{ ...validLibraryItem, title: '' }], nextCursor: null },
    { items: [{ ...validLibraryItem, title: 'x'.repeat(201) }], nextCursor: null },
    { items: [{ ...validLibraryItem, locator: '' }], nextCursor: null },
    { items: [{ ...validLibraryItem, locator: 'x'.repeat(2049) }], nextCursor: null },
  ])('does not report an empty or readable library on incomplete result %#', async (payload) => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const read = vi.spyOn(connection.client.agent.library, 'list').mockResolvedValue(payload as never);
    mount(createAgentPorts(connection).panel, { onOpenMembers: vi.fn() });
    fireEvent.click(await screen.findByRole('tab', { name: '资料库' }));
    expect(screen.getByText('资料读取失败')).toBeTruthy();
    expect(screen.getByText('资料库返回的信息不完整，请稍后重试。')).toBeTruthy();
    expect(screen.queryByText('暂无资料')).toBeNull();
    expect(screen.queryByText('untrusted-title')).toBeNull();
    expect(screen.queryByRole('button', { name: '运行设置' })).toBeNull();
    expect(read).toHaveBeenCalledTimes(1);
  });

  it('validates library title and locator limits by Unicode code points', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const read = vi.spyOn(connection.client.agent.library, 'list');
    const port = createLibraryPort(connection.client, connection.methodAccess)!;
    for (const [field, limit] of [['title', 200], ['locator', 2048] ] as const) {
      const accepted = { ...validLibraryItem, [field]: '😀'.repeat(limit) };
      read.mockResolvedValueOnce({ items: [accepted], nextCursor: null } as never);
      await expect(port('worker')).resolves.toEqual({ items: [accepted], nextCursor: null });
      const rejected = { ...validLibraryItem, [field]: '😀'.repeat(limit + 1) };
      read.mockResolvedValueOnce({ items: [rejected], nextCursor: null } as never);
      await expect(port('worker')).rejects.toMatchObject({ code: 'AGENT_RESPONSE_INVALID' });
    }
  });

  it('rechecks the same Agent on session switch without retaining the previous library', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const read = vi.spyOn(connection.client.agent.library, 'list');
    const ports = createAgentPorts(connection).panel;
    const props = {
      agentId: 'worker', ports, shell: fakeShell(), avatar: { look: null, image: null }, onDeleted: vi.fn(),
    };
    const { rerender } = render(<Panel {...props} sessionIdentity="first" />);
    fireEvent.click(await screen.findByRole('tab', { name: '资料库' }));
    expect(await screen.findByRole('list', { name: '资料库' })).toBeTruthy();
    read.mockResolvedValueOnce({ items: [], nextCursor: null });
    rerender(<Panel {...props} sessionIdentity="second" />);
    expect(screen.queryByRole('list', { name: '资料库' })).toBeNull();
    expect(read).toHaveBeenCalledTimes(2);
    expect(await screen.findByText('暂无资料')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '运行设置' })).toBeNull();
  });

  it('does not expose the previous session cell or run-settings action while the replacement cell is pending', async () => {
    let finish!: (value: AgentCellGetResult) => void;
    const pending = new Promise<AgentCellGetResult>((resolve) => { finish = resolve; });
    const cellGet = vi.fn<NonNullable<AgentPanelPorts['cellGet']>>();
    cellGet.mockResolvedValueOnce(cellResult()).mockReturnValueOnce(pending);
    const ports: AgentPanelPorts = {
      list: async () => [row('online')],
      cellGet,
      library: async () => ({ items: [], nextCursor: null }),
    };
    const onOpenMembers = vi.fn();
    const props = { agentId: 'worker', ports, shell: fakeShell(), avatar: { look: null, image: null }, onOpenMembers };
    const { rerender } = render(<Panel {...props} sessionIdentity="first" />);
    fireEvent.click(await screen.findByRole('tab', { name: '资料库' }));
    await screen.findByText('暂无资料');
    fireEvent.click(screen.getByRole('button', { name: '运行设置' }));
    expect(onOpenMembers).toHaveBeenCalledTimes(1);

    rerender(<Panel {...props} sessionIdentity="second" />);
    expect(screen.queryByRole('button', { name: '运行设置' })).toBeNull();
    expect(onOpenMembers).toHaveBeenCalledTimes(1);
    await act(async () => finish(cellResult()));
    await screen.findByText('暂无资料');
    fireEvent.click(screen.getByRole('button', { name: '运行设置' }));
    expect(onOpenMembers).toHaveBeenCalledTimes(2);
  });

  it('shows the settings rows and the library from the examples', async () => {
    const ports = await mockPanelPorts({ scenario: 'success' });
    mount(ports);

    await waitFor(() => expect(screen.getByRole('heading', { name: 'worker' })).toBeTruthy());
    expect(screen.getByText('1 个 harness')).toBeTruthy();
    expect(screen.getByText('/work/worker')).toBeTruthy();
    expect(screen.getByText('网关账号')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '网关账号' })).toBeNull();
    expect(screen.getByText('未绑定')).toBeTruthy();
    expect(screen.getByText('状态未知')).toBeTruthy();
    expect(screen.getByRole('switch', { name: '启用' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy();

    const tabs = screen.getByRole('tablist', { name: 'Agent 面板' });
    expect(within(tabs).getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['资料库', '设置']);
    fireEvent.click(within(tabs).getByRole('tab', { name: '资料库' }));
    await waitFor(() => expect(screen.getByRole('list', { name: '资料库' })).toBeTruthy());
    const items = within(screen.getByRole('list', { name: '资料库' })).getAllByRole('listitem');
    expect(items.length).toBeGreaterThan(0);
    expect(items[0]!.textContent).toContain('release notes v1.4.0');
    expect(items[0]!.textContent).toContain('OrgFS');
  });

  it('lists the preview rows and deletes, then closes the panel and toasts', async () => {
    const ports = await mockPanelPorts({ scenario: 'success' });
    const { shell, onDeleted } = mount(ports);
    await waitFor(() => expect(screen.getByRole('button', { name: '删除 Agent' })).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '删除 Agent' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 worker' });
    await waitFor(() => expect(within(dialog).getByText('解除 1 个')).toBeTruthy());
    expect(within(dialog).getByText('<agent-home>/workspace')).toBeTruthy();
    expect(within(dialog).getByText('worker-duty')).toBeTruthy();
    expect(within(dialog).getByText('1 条')).toBeTruthy();
    expect(within(dialog).queryByText('模型绑定清理')).toBeNull();

    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });
    await waitFor(() => expect(shell.close).toHaveBeenCalled());
    expect(shell.toast).toHaveBeenCalledWith('已删除 worker');
    expect(onDeleted).toHaveBeenCalledTimes(1);
  });

  it('rereads the preview when the daemon answers PREVIEW_EXPIRED and deletes nothing', async () => {
    const ports = await mockPanelPorts({ scenario: 'success', cases: { 'agent.destroy': 'expired' } });
    const { shell } = mount(ports);
    await waitFor(() => expect(screen.getByRole('button', { name: '删除 Agent' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '删除 Agent' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 worker' });
    await waitFor(() => expect(within(dialog).getByText('解除 1 个')).toBeTruthy());

    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });
    await waitFor(() => expect(within(dialog).getByText(PREVIEW_EXPIRED_TEXT)).toBeTruthy());
    expect(shell.close).not.toHaveBeenCalled();
  });

  it('keeps the rename dialog and toasts the declared text on the name-taken example', async () => {
    const ports = await mockPanelPorts({ scenario: 'success', cases: { 'agent.rename': 'name-taken' } });
    const { shell } = mount(ports);
    await waitFor(() => expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '编辑资料' }));
    const dialog = await screen.findByRole('dialog', { name: '编辑资料 worker' });
    fireEvent.change(within(dialog).getByLabelText('名字'), { target: { value: 'builder' } });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存' })); });

    await waitFor(() => expect(shell.notify).toHaveBeenCalledWith({ tone: 'error', text: '名称已被占用：本机已有同名 Agent。' }));
    expect(shell.toast).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: '编辑资料 worker' })).toBeTruthy();
  });

  it('keeps 资料库 tab with refusal warning while leaving out 启用 and 删除 when the catalog refuses their methods', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const refused = new Set(['agent.library.list', 'agent.stop', 'agent.destroy']);
    const methodAccess = (method: string) => (refused.has(method)
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true });
    const ports = createAgentPorts({ client: bootstrap.connection.client, methodAccess }).panel;
    expect(ports.library?.refusal).toEqual({ code: 'METHOD_NOT_FOUND', source: 'agent.library.list' });
    expect(ports.runtime).toBeUndefined();
    expect(ports.destroy).toBeUndefined();
    expect(ports.list).toBeDefined();
    const { shell } = mount(ports);

    await waitFor(() => expect(screen.getByRole('heading', { name: 'worker' })).toBeTruthy());
    const tabs = screen.getByRole('tablist', { name: 'Agent 面板' });
    expect(within(tabs).getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['资料库', '设置']);
    fireEvent.click(within(tabs).getByRole('tab', { name: '资料库' }));
    expect(shell.notify).toHaveBeenCalledWith(expect.objectContaining({
      tone: 'warning',
      text: '资料库暂不可用。',
      source: 'agent.library.list · METHOD_NOT_FOUND',
      autoDismiss: true,
    }));
    expect(screen.queryByText(/还没有资料|暂无资料/)).toBeNull();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy();
  });

  it.each([
    ['agent.destroy.preview', '删除 Agent'],
    ['agent.destroy', '删除 Agent'],
    ['agent.rename', '编辑资料'],
  ])('hides the action and sends no request when %s is denied', async (method, label) => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    try {
      const methodAccess = (name: string) => (name === method
        ? { available: false, code: 'METHOD_NOT_CALLABLE' }
        : bootstrap.connection.methodAccess(name));
      mount(createAgentPorts({ client: bootstrap.connection.client, methodAccess }).panel);
      await screen.findByRole('heading', { name: 'worker' });
      expect(screen.queryByRole('button', { name: label })).toBeNull();
      const methods = invoke.mock.calls.map(([name]) => name);
      expect(methods).toContain('agent.list');
      expect(methods).not.toContain(method);
      if (label === '删除 Agent') expect(methods).not.toContain('agent.destroy.preview');
    } finally {
      invoke.mockRestore();
    }
  });

  it.each(['preview', 'execute'] as const)('hides deletion when the generated %s handler is absent', async (missing) => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const original = connection.client;
    const previewPort = vi.fn(original.agent.destroy.preview);
    const executePort = vi.fn((params: Parameters<typeof original.agent.destroy>[0]) => original.agent.destroy(params));
    const destroy = missing === 'preview' ? executePort : { preview: previewPort };
    const client = { ...original, agent: { ...original.agent, destroy } } as unknown as GeneratedClient;
    mount(createAgentPorts({ client, methodAccess: connection.methodAccess }).panel);
    await screen.findByRole('heading', { name: 'worker' });
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(previewPort).not.toHaveBeenCalled();
    expect(executePort).not.toHaveBeenCalled();
  });

  it('registers the agent panel in the agents route module', () => {
    expect(typeof agentsModule.panels?.agent).toBe('function');
  });
});

describe('Agent panel on fake ports', () => {
  it('resolves only the published entry of the exact registered Agent, including encoded member names', async () => {
    const agent = row('offline');
    const result = cellResult();
    result.cell.members.push({ role: 'harness', ref: 'copy editor' });
    result.cell.params['cell.entry'] = 'copy editor';
    const ports = { list: async () => [agent], cellGet: async () => result };
    const entry = await readTrialEntry(ports, 'a.worker');
    expect(entry?.uri).toBe(agent.uri);
    expect(entry?.matches(agent.uri + '@copy%20editor')).toBe(true);
    for (const address of [agent.uri, agent.uri + '@review', agent.uri + '@bad%', 'agent:acme:node-2:worker@copy%20editor',
      'agent:other:node-1:worker@copy%20editor', 'agent:acme:node-1:other@copy%20editor']) {
      expect(entry?.matches(address)).toBe(false);
    }
    expect(await readTrialEntry(ports, agent.actor)).toBeNull();
    expect(await readTrialEntry({ ...ports, list: async () => [agent, agent] }, 'a.worker')).toBeNull();
    expect(await readTrialEntry({ ...ports, cellGet: async () => { throw new Error('gone'); } }, 'a.worker')).toBeNull();
    result.cell.params['cell.entry'] = 'lark';
    expect(await readTrialEntry(ports, 'a.worker')).toBeNull();
    result.cell.members = [{ role: 'harness', ref: agent.uri }];
    result.cell.params['cell.entry'] = agent.uri;
    expect((await readTrialEntry(ports, 'a.worker'))?.matches(agent.uri)).toBe(true);
  });

  it('says when the earlier conversation was not resumed', async () => {
    mount({ list: async () => [row('online', { newSession: true })], cellGet: async () => cellResult() });

    await screen.findByText('运行中 · 本机 · 没有可以接续的会话，已新开');
  });

  it('names the member that has the conversation of a member that was not started', async () => {
    mount({ list: async () => [row('online', { sessionInUse: [{ member: 'second', usedBy: 'first' }] })],
      cellGet: async () => cellResult() });

    await screen.findByText('运行中 · 本机 · 成员 second 没有启动：会话正被成员 first 使用');
  });

  it.each([
    ['ended', '更新 mobe 时，旧版打开的程序已经结束；如果当时正在回答，那次没答完的回答丢了。消息都还在'],
    ['not-ended', '还不能确认旧版打开的程序已经结束，所以没有启动新的。消息都还在；发消息给它、手动启动或重启 mobe 时会再试一次，一直不行就重启电脑'],
    ['unknown', '认不出这个程序是不是更新 mobe 之前打开的，所以没有动它。如果它收不到新消息，请停止这个 Agent 再启动'],
  ])('shows the old program result next to the member: %s', async (result, message) => {
    const api = createTestAgentsApi({
      request: async () => ({
        ok: true,
        agents: [{
          actor: 'worker',
          agentId: 'a.worker',
          uri: 'agent:acme:node-1:worker',
          displayName: 'Worker',
          owner: 'acme',
          machine: 'node-1',
          harness: 'claude',
          cwd: '/work/worker',
          runState: { state: 'idle', certainty: 'observed', observationHealth: 'current' },
          oldPrograms: [{ member: 'second', result }],
        }],
        agentsWithoutRoutine: [],
      }),
    });
    mount({ list: () => api.list(), cellGet: async () => cellResult() });

    const text = `运行中 · 本机 · 成员 second：${message}`;
    const status = await screen.findByText(text);
    expect(status.textContent).toBe(text);
  });

  it('shows the cell rows: harness and adapter counts, responsibility and the adapter it holds', async () => {
    const ports: AgentPanelPorts = { list: async () => [row('online')], cellGet: async () => cellResult() };
    const onOpenMembers = vi.fn();
    const onOpenCredential = vi.fn();
    mount(ports, { onOpenMembers, onOpenCredential });

    await waitFor(() => expect(screen.getByRole('heading', { name: 'Worker' })).toBeTruthy());
    expect(screen.getByText('运行中 · 本机')).toBeTruthy();
    expect(screen.getByText('Reviews releases.')).toBeTruthy();
    expect(screen.getByText('lark-research')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '2 个 harness · 1 个平台接入' }));
    fireEvent.click(screen.getByRole('button', { name: '网关账号' }));
    expect(onOpenMembers).toHaveBeenCalledTimes(1);
    expect(onOpenCredential).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('button', { name: '编辑资料' })).toBeNull();
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '编辑资料' })).toBeNull();
    expect(screen.queryByRole('button', { name: /recap/ })).toBeNull();
  });

  it('does not send a name-only start when a multi-member Agent has no entry', async () => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const { shell } = mount({ list: async () => [row('offline')], runtime, cellGet: async () => cellResult() });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await waitFor(() => expect(screen.getByText('有 2 个 harness，请先选默认 harness')).toBeTruthy());
    expect(toggle).toBeDisabled();
    fireEvent.click(toggle);
    expect(runtime).not.toHaveBeenCalled();
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it.each(['alias', 'unbound', 'stale'])('blocks a start with an unsafe %s member configuration', async (issue) => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const cell = cellResult();
    const agent = row('offline');
    const member = issue === 'alias' ? agent.actor : 'lead';
    cell.cell.members = [{ ref: agent.uri, role: 'harness' }, { ref: member, role: 'harness' }];
    cell.cell.params['cell.entry'] = member;
    cell.cell.params['cell.members'] = { [member]: { kind: 'claude', ...(issue === 'unbound' ? { model: 'test/m1' } : {}) } };
    const readMember = vi.fn(async () => ({
      agentId: agent.agentId!, member, cleanupPending: false, operation: null, binding: null,
      cell: { revision: issue === 'stale' ? 4 : 3, intentMatches: null },
    }));
    const { shell, container } = mount({ list: async () => [agent], runtime, cellGet: async () => cell, readMember });
    fireEvent.click(await screen.findByRole('switch', { name: '启用' }));
    await waitFor(() => expect(container.querySelector('.agent-panel__reason')?.textContent).toBeTruthy());
    expect(shell.notify).not.toHaveBeenCalled();
    expect(runtime).not.toHaveBeenCalled();
  });

  it.each(['claude', 'codex', 'pi'])('asks for a saved model before enabling %s', async (kind) => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const cell = cellResult();
    cell.cell.params['cell.entry'] = 'lead';
    cell.cell.params['cell.members'] = { lead: { kind } };
    mount({ list: async () => [row('offline')], runtime, cellGet: async () => cell, readMember: readUnboundLead });

    fireEvent.click(await screen.findByRole('switch', { name: '启用' }));

    expect(await screen.findByText(/先.*选.*模型/)).toBeVisible();
    expect(runtime).not.toHaveBeenCalled();
  });

  it('enables agy directly without requiring a saved model', async () => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const cell = cellResult();
    cell.cell.params['cell.entry'] = 'lead';
    cell.cell.params['cell.members'] = { lead: { kind: 'agy' } };
    mount({ list: async () => [row('offline')], runtime, cellGet: async () => cell, readMember: readUnboundLead });

    fireEvent.click(await screen.findByRole('switch', { name: '启用' }));

    await waitFor(() => expect(runtime).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/先.*选.*模型/)).toBeNull();
  });

  it.each(['cellGet', 'readMember'] as const)('refuses to launch when %s cannot verify the selected member', async (missing) => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const ports: AgentPanelPorts = { list: async () => [row('offline')], runtime, ...launchPorts(), [missing]: undefined };
    const { shell } = mount(ports);
    fireEvent.click(await screen.findByRole('switch', { name: '启用' }));
    await waitFor(() => expect(screen.getByText(/刷新/)).toBeTruthy());
    expect(shell.notify).not.toHaveBeenCalled();
    expect(runtime).not.toHaveBeenCalled();
  });

  it('starts the selected entry and honors its published runtime, not the first member', async () => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const cell = cellResult();
    cell.cell.params['cell.entry'] = 'review';
    cell.cell.params['cell.members'] = { lead: { kind: 'claude' }, review: { kind: 'codex', model: MODEL } };
    const readMember = vi.fn(readBoundMember('review', 'codex'));
    mount({ list: async () => [row('offline')], runtime, cellGet: async () => cell, readMember });
    fireEvent.click(await screen.findByRole('switch', { name: '启用' }));
    await waitFor(() => expect(runtime).toHaveBeenCalledTimes(1));
    expect(runtime).toHaveBeenCalledWith('start', 'worker', { member: 'review', harness: 'codex' });
  });

  it.each([
    ['node-1', 'worker', 'depart%2Fhere', true],
    ['foreign', 'worker', 'depart%2Fhere', false],
    ['node-1', 'another', 'depart%2Fhere', false],
    ['node-1', 'worker', 'review', false],
    ['node-1', 'worker', 'bad%escape', false],
  ] as const)('checks the selected local entry on %s for %s and %s', async (node, actor, ref, checked) => {
    const targetUri = `agent:acme:${node}:${actor}@${ref}`;
    const cell = cellResult();
    cell.cell.members[0]!.ref = 'depart/here';
    cell.cell.params['cell.entry'] = 'depart/here';
    const targets = vi.fn(async () => [{ targetKind: 'agent' as const, actor: targetUri, targetUri, status: 'online', deliverable: true as const }]);
    const runtime = vi.fn<RuntimeActionHandler>();
    mount({ list: async () => [row('offline')], runtime, cellGet: async () => cell, targets });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    expect(toggle.getAttribute('aria-checked')).toEqual(String(checked));
    expect(runtime).not.toHaveBeenCalled();
  });

  it('cancels or rechecks the directory decision before starting a Pi member', async () => {
    const cell = cellResult();
    cell.cell.params['cell.entry'] = 'lead';
    cell.cell.params['cell.members'] = { lead: { kind: 'pi', model: MODEL } };
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const cellGet = vi.fn(async () => structuredClone(cell));
    const shell = fakeShell();
    const readMember = readBoundMember('lead', 'pi');
    const input = { agentId: 'worker', ports: { list: async () => [row('offline')], runtime, cellGet, readMember }, shell, avatar: { look: null, image: null } };
    const { result } = renderHook(() => useAgentPanelController(input));
    function start() {
      result.current.actions.onToggle?.(true);
    }
    await waitFor(() => expect(result.current.actions.onToggle).toBeDefined());
    await act(async () => { start(); start(); });
    const first = result.current.directoryDialog!;
    expect(first.body).toContain('/work/worker');
    await act(async () => first.onCancel());
    expect(runtime).not.toHaveBeenCalled();
    await act(async () => start());
    cell.cell.revision += 1;
    await act(async () => result.current.directoryDialog?.onConfirm());
    expect(runtime).not.toHaveBeenCalled();
    expect(result.current.model.enabled.reason).toContain('刷新');
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it.each([
    { on: true, dispatched: true, unknown: false },
    { on: false, dispatched: true, unknown: false },
    { on: true, dispatched: true, unknown: true },
    { on: true, dispatched: false, unknown: false },
  ])('refreshes only the shared directory after close ($on, $dispatched, $unknown)', async ({ on, dispatched, unknown }) => {
    let finish: (outcome: RuntimeActionOutcome) => void = () => {};
    const runtime = vi.fn(() => new Promise<RuntimeActionOutcome>((resolve) => { finish = resolve; }));
    const list = vi.fn(async () => [row(on ? 'offline' : 'online')]);
    const input = { agentId: 'worker', ports: { list, runtime, ...launchPorts() }, shell: fakeShell(),
      sessionIdentity: 'original', onRuntimeChange: vi.fn(), avatar: { look: null, image: null } };
    const { result, unmount } = renderHook(() => useAgentPanelController(input));
    await waitFor(() => expect(result.current.actions.onToggle).toBeDefined());
    act(() => {
      result.current.actions.onToggle?.(on);
      result.current.actions.onToggle?.(on);
    });
    await waitFor(() => expect(runtime).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => {
      finish({ tone: unknown ? 'error' : 'status', text: unknown ? '结果未知' : '操作已返回', dispatched, awaitingObservation: unknown });
    });
    expect(input.onRuntimeChange).toHaveBeenCalledTimes(dispatched ? 1 : 0);
    expect(input.shell.toast).not.toHaveBeenCalled();
    expect(input.shell.notify).not.toHaveBeenCalled();
    expect(list).toHaveBeenCalledTimes(1);
    expect(runtime).toHaveBeenCalledTimes(1);
  });

  it('does not send a late stop result to another session or its panel', async () => {
    let finish!: (outcome: RuntimeActionOutcome) => void;
    const runtime = vi.fn(() => new Promise<RuntimeActionOutcome>(resolve => { finish = resolve; }));
    const ports = { list: vi.fn(async () => [row('online')]), runtime, ...launchPorts() };
    const original = { agentId: 'worker', ports, sessionIdentity: 'first', shell: fakeShell(),
      onRuntimeChange: vi.fn(), avatar: { look: null, image: null } };
    const next = { ...original, sessionIdentity: 'second', shell: fakeShell(), onRuntimeChange: vi.fn() };
    const { result, rerender } = renderHook(input => useAgentPanelController(input), { initialProps: original });
    await waitFor(() => expect(result.current.actions.onToggle).toBeDefined());
    act(() => { result.current.actions.onToggle?.(false); });
    expect(runtime).toHaveBeenCalledTimes(1);
    rerender(next);
    await act(async () => { finish({ tone: 'status', text: '已停止', dispatched: true }); });
    expect(next.onRuntimeChange).not.toHaveBeenCalled();
    expect(next.shell.toast).not.toHaveBeenCalled();
    expect(runtime).toHaveBeenCalledTimes(1);
  });

  it.each([true, false])('invalidates the shared Agent directory only for dispatched starts (%s)', async dispatched => {
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched });
    const reload = vi.fn();
    const list = vi.fn(async () => [row('offline', { main: true })]);
    mount({ list, runtime, ...launchPorts() }, { onRuntimeChange: reload });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await act(async () => { fireEvent.click(toggle); });
    expect(runtime).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledTimes(dispatched ? 1 : 0);
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });

  it('starts the agent, toasts the outcome and follows the reread row', async () => {
    let running = false;
    const runtime: RuntimeActionHandler = vi.fn(async () => {
      running = true;
      return { tone: 'status' as const, text: '启动已受理，运行中。', dispatched: true };
    });
    const list = vi.fn(async () => [row(running ? 'online' : 'offline')]);
    const { shell } = mount({ list, runtime, ...launchPorts() });

    await waitFor(() => expect(screen.getByRole('switch', { name: '启用' }).getAttribute('aria-checked')).toBe('false'));
    await act(async () => { fireEvent.click(screen.getByRole('switch', { name: '启用' })); });

    await waitFor(() => expect(screen.getByRole('switch', { name: '启用' }).getAttribute('aria-checked')).toBe('true'));
    expect(runtime).toHaveBeenCalledWith('start', 'worker', { member: 'lead', harness: 'claude' });
    expect(shell.toast).toHaveBeenCalledWith('启动已受理，运行中。');
    expect(screen.getByText('运行中 · 本机')).toBeTruthy();
  });

  it.each([true, false])('keeps stop locked until the latest panel read settles (older first: %s)', async olderFirst => {
    let finishOlder!: () => void;
    let finishLatest!: () => void;
    const older = new Promise<AgentDirectoryRow[]>(resolve => { finishOlder = () => resolve([row('online')]); });
    const latest = new Promise<AgentDirectoryRow[]>(resolve => { finishLatest = () => resolve([row('offline')]); });
    const list = vi.fn<NonNullable<AgentPanelPorts['list']>>()
      .mockResolvedValueOnce([row('online')]).mockReturnValueOnce(older).mockReturnValueOnce(latest);
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({ tone: 'status', text: '', dispatched: true });
    const input = { agentId: 'worker', ports: { list, runtime }, shell: fakeShell(),
      avatar: { look: null, image: null }, onRuntimeChange: vi.fn() };
    const view = render(<Panel {...input} liveRun={JSON.stringify(row('online').runState)} />);
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await act(async () => { fireEvent.click(toggle); });
    expect(input.onRuntimeChange).toHaveBeenCalledTimes(1);
    expect(list).toHaveBeenCalledTimes(2);
    view.rerender(<Panel {...input} liveRun={JSON.stringify(row('offline').runState)} />);
    expect(list).toHaveBeenCalledTimes(3);
    if (olderFirst) await act(async () => { finishOlder(); });
    expect(toggle).toBeDisabled();
    fireEvent.click(toggle);
    expect(runtime).toHaveBeenCalledExactlyOnceWith('stop', 'worker');
    await act(async () => { finishLatest(); });
    expect(toggle).toBeEnabled();
    expect(toggle).not.toBeChecked();
    if (!olderFirst) await act(async () => { finishOlder(); });
    expect(toggle).not.toBeChecked();
    expect(runtime).toHaveBeenCalledTimes(1);
  });

  it('stops the Agent once and uses its reread state and working directory', async () => {
    const list = vi.fn<NonNullable<AgentPanelPorts['list']>>()
      .mockResolvedValueOnce([row('online')])
      .mockResolvedValueOnce([row('offline', { cwd: '/work/relocated' })]);
    const runtime = vi.fn<RuntimeActionHandler>().mockResolvedValue({
      tone: 'status', text: '已停止。', dispatched: true,
    });
    const { shell } = mount({ list, runtime }, { agentId: 'a.worker' });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByText('/work/worker')).toBeTruthy();
    await act(async () => { fireEvent.click(toggle); });
    await screen.findByText('/work/relocated');
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText('已停止')).toBeTruthy();
    expect(runtime).toHaveBeenCalledExactlyOnceWith('stop', 'a.worker');
    expect(list).toHaveBeenCalledTimes(2);
    expect(shell.toast).toHaveBeenCalledExactlyOnceWith('已停止。');
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it('says an Agent the daemon holds no process for is not running, instead of stopped', async () => {
    mount({ list: async () => [row('offline', { runState: { runtime: 'offline', noProcess: true } })] });
    await screen.findByRole('heading', { name: 'Worker' });
    expect(screen.getByText('未运行')).toBeTruthy();
    expect(screen.queryByText('已停止')).toBeNull();
    expect(screen.queryByText('状态未知')).toBeNull();
  });

  it('does not infer runtime or Cell facts from directory identity alone', async () => {
    const { shell } = mount({ list: async () => [row('unknown', { cwd: null })] });
    await screen.findByRole('heading', { name: 'Worker' });
    expect(screen.getByText('状态未知')).toBeTruthy();
    expect(screen.queryByText('运行中 · 本机')).toBeNull();
    expect(screen.queryByText('已停止')).toBeNull();
    expect(screen.queryByText('工作目录')).toBeNull();
    expect(screen.queryByText('还没有成员')).toBeNull();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it.each(['online', 'offline'] as const)('shows 正在删除 ahead of the %s run label while a deletion is in progress', async (runtime) => {
    mount({ list: async () => [row(runtime, { deleting: true })] });
    await screen.findByRole('heading', { name: 'Worker' });
    expect(screen.getByText('正在删除')).toBeTruthy();
    expect(screen.queryByText('运行中 · 本机')).toBeNull();
    expect(screen.queryByText('已停止')).toBeNull();
    expect(screen.queryByText('状态未知')).toBeNull();
  });

  it.each(['preview', 'execute'] as const)('presents a late %s refusal without dismissing or reporting a deleted Agent', async (stage) => {
    const denied = async () => { throw new AgentRequestError('CALLER_NOT_AUTHORIZED', 'opaque denial', 'dispatched'); };
    const previewDestroy = vi.fn(stage === 'preview' ? denied : async () => preview(Number.MAX_SAFE_INTEGER));
    const destroy = vi.fn(denied);
    const { shell, onDeleted } = mount({ list: async () => [row('offline')], previewDestroy, destroy });
    fireEvent.click(await screen.findByRole('button', { name: '删除 Agent' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 Worker' });
    if (stage === 'execute') {
      await within(dialog).findByText('/home/worker');
      await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });
      expect(destroy).toHaveBeenCalledExactlyOnceWith('op-1');
    } else {
      expect(destroy).not.toHaveBeenCalled();
    }
    expect((await within(dialog).findByRole('alert')).textContent).toBe('当前身份无权执行该操作。');
    expect(previewDestroy).toHaveBeenCalledExactlyOnceWith('worker');
    expect(onDeleted).not.toHaveBeenCalled();
    expect(shell.close).not.toHaveBeenCalled();
    expect(shell.toast).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(screen.getByRole('heading', { name: 'Worker' })).toBeTruthy();
  });

  it('keeps the observed state while stop is pending and reports a failed stop', async () => {
    let release: () => void = () => undefined;
    const runtime: RuntimeActionHandler = vi.fn(() => new Promise<RuntimeActionOutcome>((resolve) => {
      release = () => resolve({ tone: 'error' as const, text: '停止失败。', dispatched: true });
    }));
    const { shell } = mount({ list: async () => [row('online')], runtime });

    await waitFor(() => expect(screen.getByRole('switch', { name: '启用' }).getAttribute('aria-checked')).toBe('true'));
    fireEvent.click(screen.getByRole('switch', { name: '启用' }));
    const pending = screen.getByRole('switch', { name: '启用' });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByText(/已停用|已停止/)).toBeNull();
    fireEvent.click(pending);
    expect(runtime).toHaveBeenCalledTimes(1);

    await act(async () => { release(); });
    await waitFor(() => expect((screen.getByRole('switch', { name: '启用' }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByRole('switch', { name: '启用' }).getAttribute('aria-checked')).toBe('true');
    expect(runtime).toHaveBeenCalledWith('stop', 'worker');
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'error', text: '停止失败。' });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('refuses an empty name without calling rename', async () => {
    const rename = vi.fn(async () => undefined);
    const { shell } = mount({ list: async () => [row('offline')], rename });
    await waitFor(() => expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '编辑资料' }));
    const dialog = await screen.findByRole('dialog', { name: '编辑资料 Worker' });
    fireEvent.change(within(dialog).getByLabelText('名字'), { target: { value: '   ' } });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存' })); });

    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: EMPTY_NAME_TEXT });
    expect(shell.toast).not.toHaveBeenCalled();
    expect(rename).not.toHaveBeenCalled();
  });

  it('renames by agent id and rereads the list', async () => {
    let name = 'Worker';
    const rename = vi.fn(async (_id: string, displayName: string) => { name = displayName; });
    const { shell } = mount({ list: async () => [row('offline', { displayName: name })], rename }, { agentId: 'a.worker' });
    await waitFor(() => expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '编辑资料' }));
    const dialog = await screen.findByRole('dialog', { name: '编辑资料 Worker' });
    fireEvent.change(within(dialog).getByLabelText('名字'), { target: { value: '研究助手' } });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存' })); });

    expect(rename).toHaveBeenCalledWith('a.worker', '研究助手');
    await waitFor(() => expect(screen.getByRole('heading', { name: '研究助手' })).toBeTruthy());
    expect(shell.toast).toHaveBeenCalledWith('已改名为 研究助手');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('rereads a preview whose time ran out instead of deleting on it, and shows the model binding cleanup', async () => {
    let clock = 1_000;
    const previewDestroy = vi.fn(async () => preview(clock + 500, `op-${previewDestroy.mock.calls.length}`));
    const destroy = vi.fn(async () => ({ ok: true }));
    mount({ list: async () => [row('offline')], previewDestroy, destroy }, { now: () => clock });
    await waitFor(() => expect(screen.getByRole('button', { name: '删除 Agent' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '删除 Agent' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 Worker' });
    await waitFor(() => expect(within(dialog).getByText('2 个绑定 · 1 个操作')).toBeTruthy());
    expect(within(dialog).getAllByText('无', { selector: 'dd' })).toHaveLength(2);

    clock = 2_000;
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });
    await waitFor(() => expect(within(dialog).getByText(PREVIEW_EXPIRED_TEXT)).toBeTruthy());
    expect(destroy).not.toHaveBeenCalled();
    expect(previewDestroy).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['DAEMON_UNAVAILABLE', 'unknown'],
    ['AGENT_DESTROY_SETTLEMENT_UNKNOWN', 'dispatched'],
    ['LIFECYCLE_OPERATION_UNSETTLED', 'dispatched'],
    ['SUBMIT_OUTCOME_UNKNOWN', 'dispatched'],
    ['DOMAIN_COMMAND_TIMEOUT', 'dispatched'],
    ['OPERATION_IN_PROGRESS', 'dispatched'],
    ['MODEL_CONFIGURATION_INCOMPLETE', 'dispatched'],
  ] as const)('does not resend a delete after %s', async (code, dispatch) => {
    const destroy = vi.fn(async () => { throw new AgentRequestError(code, 'lost', dispatch); });
    mount({ list: async () => [row('offline')], previewDestroy: async () => preview(Number.MAX_SAFE_INTEGER), destroy });
    await waitFor(() => expect(screen.getByRole('button', { name: '删除 Agent' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '删除 Agent' }));
    const dialog = await screen.findByRole('dialog', { name: '删除 Worker' });
    await waitFor(() => expect(within(dialog).getByText('/home/worker')).toBeTruthy());
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });

    await waitFor(() => expect(within(dialog).getByRole('alert')).toBeTruthy());
    expect((within(dialog).getByRole('button', { name: '删除 Agent' }) as HTMLButtonElement).disabled).toBe(true);
    expect(destroy).toHaveBeenCalledTimes(1);
  });

  it('closes itself and toasts when the agent is gone from the list', async () => {
    const { shell } = mount({ list: async () => [row('offline', { actor: 'other', agentId: 'a.other' })] });
    await waitFor(() => expect(shell.close).toHaveBeenCalledTimes(1));
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: GONE_TEXT });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('treats AGENT_NOT_FOUND from the cell read as gone', async () => {
    const { shell } = mount({
      list: async () => [row('offline')],
      cellGet: async () => { throw new AgentRequestError('AGENT_NOT_FOUND', 'missing', 'dispatched'); },
    });
    await waitFor(() => expect(shell.close).toHaveBeenCalledTimes(1));
    expect(shell.notify).toHaveBeenCalledWith({ tone: 'warning', text: GONE_TEXT });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('shows a list failure with 重试 and recovers on retry', async () => {
    let fail = true;
    const list = vi.fn(async () => {
      if (fail) throw new AgentRequestError('DAEMON_UNAVAILABLE', 'down', 'not-dispatched');
      return [row('offline')];
    });
    mount({ list });
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
    fail = false;
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重试' })); });
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Worker' })).toBeTruthy());
  });

  it('says the list cannot be read when there are no ports, and still closes', () => {
    const { shell } = mount(undefined);
    expect(screen.getByText('这个会话读不到 Agent 列表')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '关闭面板' }));
    expect(shell.close).toHaveBeenCalledTimes(1);
  });

  it('renders 编辑资料 and the recap link only with their actions', async () => {
    const onEdit = vi.fn();
    const onOpenRecap = vi.fn();
    mount({ list: async () => [row('offline')] }, { onEdit, onOpenRecap });
    await waitFor(() => expect(screen.getByRole('button', { name: '编辑资料' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '编辑资料' }));
    fireEvent.click(screen.getByRole('button', { name: '这个对话推送到动态的 recap →' }));
    expect(onEdit).toHaveBeenCalledTimes(1);
    expect(onOpenRecap).toHaveBeenCalledTimes(1);
  });

  it('formats library times relatively', () => {
    const now = Date.UTC(2026, 11, 9, 12);
    expect(relativeTime(now - 10_000, now)).toBe('刚刚');
    expect(relativeTime(now - 5 * 60_000, now)).toBe('5 分钟前');
    expect(relativeTime(now - 3 * 3_600_000, now)).toBe('3 小时前');
    expect(relativeTime(now - 2 * 86_400_000, now)).toBe('2 天前');
  });
});

describe('Agent panel state line while the program stands at its own question', () => {
  const standing = (waiting: string, runtime = 'online') => ({ runState: { runtime, waiting } }) as Partial<AgentDirectoryRow>;

  it.each([
    ['trust', 'online', '等你在终端里确认是否信任这个文件夹'], ['trust', 'unknown', '等你在终端里确认是否信任这个文件夹'],
    ['starting', 'unknown', '正在启动'],
  ])('says %s (%s)', async (waiting, runtime, text) => {
    mount({ list: async () => [row('online', standing(waiting, runtime))] });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.queryByText(/运行中 · 本机|状态未知/)).toBeNull();
  });

  it('reads the Agent again when the directory reports another state', async () => {
    let current = row('online', standing('trust'));
    const list = vi.fn(async () => [current]);
    const ports: AgentPanelPorts = { list };
    const input = { agentId: 'worker', ports, shell: fakeShell(), avatar: { look: null, image: null } };
    const live = () => ({ liveRun: JSON.stringify(current.runState) });
    const view = render(<Panel {...input} {...live()} />);
    expect(await screen.findByText('等你在终端里确认是否信任这个文件夹')).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(1);
    current = row('online');
    view.rerender(<Panel {...input} {...live()} />);
    expect(await screen.findByText('运行中 · 本机')).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });
});
