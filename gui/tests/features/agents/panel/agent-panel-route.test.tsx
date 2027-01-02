/**
 * GUI rework P2 layer 5 (2026-12-09; P2-plan §1.7, §1.8, §2.1): the agents route module inside the real shell on the
 * in-browser Contract Mock. The object panel opens in the shell's panel slot from `panels.agent`; 编辑资料 closes it and
 * opens the edit page; the edit page's 「删除 Agent」 uses the shared dialog and returns to chat after a deletion.
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HttpTransport } from '../../../../src/client';

import { AppShell } from '../../../../src/app/AppShell';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../../src/app/capabilities';
import { createRouteRegistry } from '../../../../src/app/routes';
import { agentsModule } from '../../../../src/app/routes/agents';
import { conversationsModule } from '../../../../src/app/routes/conversations';
import { connectContractMock } from '../../../../src/dev/contract-mock/index';
import { appReducer, createEmptyState } from '../../../../src/state/appReducer';
import type { AppAction, AppState } from '../../../../src/state/types';

const registry = createRouteRegistry([agentsModule]);
const chatRegistry = createRouteRegistry([agentsModule, conversationsModule]);
let latest: AppState | undefined;

function Harness({ capabilities, path, chat }: { readonly capabilities: GuiCapabilities; readonly path: readonly AppAction[]; chat?: boolean }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => path.reduce(appReducer, createEmptyState()));
  latest = state;
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <AppShell state={state} dispatch={dispatch} registry={chat ? chatRegistry : registry} />
    </GuiCapabilitiesProvider>
  );
}

afterEach(() => vi.restoreAllMocks());

async function mount(path: readonly AppAction[]) {
  const bootstrap = await connectContractMock({ scenario: 'success' });
  return render(<Harness capabilities={createConnectedGuiCapabilities(bootstrap.connection)} path={path} />);
}

function methodNames(invoke: { readonly mock: { readonly calls: readonly (readonly unknown[])[] } }) {
  return invoke.mock.calls.map(([method]) => method);
}

describe('agents route module in the shell', () => {
  const agentId = 'a.' + 'b'.repeat(26);
  const uri = 'agent:acme:node-1:' + agentId;
  async function directory(created = true, target?: { id: string; spaceId: string; owner: string }) {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const { client } = connection;
    const receipt = await client.agent.create({ name: 'worker' });
    const list = await client.agent.list({});
    const cell = await client.agent.cell.get({ name: 'worker' });
    vi.spyOn(client.agent.cell, 'get').mockResolvedValue(cell);
    const agent = { ...receipt.agent, agentId, uri, displayName: '小林' };
    const local = { ...list.agents[0], ...agent, lastActiveAtMs: null };
    const other = { ...local, actor: 'other', agentId: 'a.other', uri: 'agent:acme:node-1:other' };
    const create = vi.spyOn(client.agent, 'create').mockResolvedValue({ ...receipt, agent, created });
    const read = vi.spyOn(client.agent, 'list').mockResolvedValue({ ...list, agents: [other, local] });
    const targets = [other, local].map(row => ({
      targetKind: 'agent' as const, targetUri: row.uri, actor: row.uri, agentId: row.agentId,
      displayName: row.displayName, status: 'offline', deliverable: true as const,
    }));
    vi.spyOn(client, 'targets').mockImplementation(async params => ({ targets: params?.kind === 'user' ? [] : targets }));
    const find = vi.spyOn(client.conversations, 'find').mockResolvedValue({ conversationId: null });
    const start = vi.spyOn(client.agent, 'start');
    const send = vi.spyOn(client.message, 'send');
    const path = [{ type: 'navigate', page: 'agent-create', ...(target ? { directory: target } : {}) }] as const;
    const capabilities = { ...createConnectedGuiCapabilities(connection), chatSession: { actor: 'user:acme', generation: 'one' } };
    const view = render(<Harness chat capabilities={capabilities} path={path} />);
    const form = await screen.findByRole('region', { name: '创建 Agent' });
    fireEvent.change(within(form).getByLabelText(/^名字/), { target: { value: 'worker' } });
    return { ...view, path, capabilities, create, read, other, list, start, send, find, targets,
      submit: () => fireEvent.click(within(form).getByRole('button', { name: '创建' })) };
  }

  it.each(['返回创建 Agent', '完成'])('preserves the original directory across the new avatar page via %s', async back => {
    const target = { id: 'group-original', spaceId: 'space-original', owner: 'original@example.invalid' };
    const world = await directory(true, target);
    fireEvent.click(screen.getByRole('button', { name: '更换头像' }));
    if (back === '完成') fireEvent.click(await screen.findByRole('button', { name: '圆角三角' }));
    fireEvent.click(await screen.findByRole('button', { name: back }));
    const form = await screen.findByRole('region', { name: '创建 Agent' });
    expect(latest?.route).toEqual({ page: 'agent-create', directory: target });
    expect(world.create).not.toHaveBeenCalled();
    fireEvent.change(within(form).getByLabelText(/^名字/), { target: { value: 'worker' } });
    fireEvent.click(within(form).getByRole('button', { name: '创建' }));
    expect(await screen.findByText(/未能确认新 Agent 已列入原组织名录/)).toBeVisible();
    expect(world.create).toHaveBeenCalledTimes(1);
    expect(world.start).not.toHaveBeenCalled();
  });

  it('does not reuse the directory after leaving creation and opening a fresh draft', async () => {
    const target = { id: 'group-original', spaceId: 'space-original', owner: 'original@example.invalid' };
    const world = await directory(true, target);
    fireEvent.click(screen.getByRole('button', { name: '更换头像' }));
    fireEvent.click(await screen.findByRole('button', { name: '返回创建 Agent' }));
    const form = await screen.findByRole('region', { name: '创建 Agent' });
    fireEvent.click(within(form).getByRole('button', { name: /返回/ }));
    const toolbar = await screen.findByRole('toolbar', { name: '工具' });
    fireEvent.click(within(toolbar).getByRole('button', { name: '新建' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: '创建 Agent' }));
    fireEvent.click(await screen.findByRole('button', { name: '更换头像' }));
    fireEvent.click(await screen.findByRole('button', { name: '返回创建 Agent' }));
    await screen.findByRole('region', { name: '创建 Agent' });
    expect(latest?.route).toEqual({ page: 'agent-create' });
    expect(world.create).not.toHaveBeenCalled();
  });

  it('returns from optional setup to the unsubmitted Agent draft', async () => {
    const { create, start, send } = await directory();
    fireEvent.click(screen.getByRole('button', { name: '添加本机模型账号' }));
    const box = await screen.findByRole('dialog', { name: '添加本机模型账号' });
    const dialog = within(box);
    const approve = await dialog.findByRole('button', { name: '允许并读取服务商' });
    expect(dialog.queryByRole('button', { name: '添加供应商' })).toBeNull();
    fireEvent.click(approve);
    expect(await dialog.findByRole('button', { name: '添加供应商' })).toBeVisible();
    expect(dialog.queryByRole('radio')).toBeNull();
    expect(box).not.toHaveTextContent(/AI 引擎|Harness|未安装/);
    fireEvent.click(dialog.getByRole('button', { name: '返回 Agent' }));
    expect(screen.getByLabelText(/^名字/)).toHaveValue('worker');
    expect(create).not.toHaveBeenCalled();
    expect(start).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it.each([true, false])('keeps one receipt and opens only the offline same-name recipient by id, created=%s', async created => {
    const user = userEvent.setup();
    const world = await directory(created);
    world.submit();
    const page = within(await screen.findByRole('region', { name: '编辑 小林' }));
    const title = page.getByRole('heading', { name: '编辑 小林' });
    expect(title).toHaveFocus();
    expect(page.getByRole('status')).toHaveTextContent(created ? '已创建 小林' : '已找到已有 Agent 小林');
    expect(screen.getAllByText(/已创建 小林|已找到已有 Agent 小林/)).toHaveLength(1);
    await user.tab();
    expect(page.getByRole('button', { name: '开始对话' })).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(latest?.route).toEqual({ page: 'chat', targetUri: uri }));
    expect(world.find).toHaveBeenCalledExactlyOnceWith({ target: uri });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveValue('');
    expect(world.create).toHaveBeenCalledTimes(1);
    expect(world.start).not.toHaveBeenCalled();
    expect(world.send).not.toHaveBeenCalled();
    expect(latest?.openedChatTargetIds ?? []).toEqual([]);
  });

  it('does not follow a replacement after the created agent disappears', async () => {
    const world = await directory();
    world.submit();
    const button = await screen.findByRole('button', { name: '开始对话' });
    world.read.mockResolvedValue({ ...world.list, agents: [world.other] });
    fireEvent.click(button);
    await screen.findByText(/已移除|无法确认/);
    expect(latest?.route?.page).toBe('agent-edit');
    expect(world.find).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '开始对话' })).toBeNull();
  });

  it('stays on the editor if the refreshed target has another id for the same address', async () => {
    const world = await directory();
    world.submit();
    const button = await screen.findByRole('button', { name: '开始对话' });
    world.targets[1].agentId = 'a.replacement';
    fireEvent.click(button);
    await screen.findByText(/暂时无法核对聊天对象/);
    expect(world.find).not.toHaveBeenCalled();
    expect(world.send).not.toHaveBeenCalled();
    expect(latest?.route?.page).toBe('agent-edit');
  });

  it('does not show a send action without messaging permission and supports dismissal', async () => {
    const world = await directory();
    world.rerender(<Harness chat capabilities={{ ...world.capabilities, chatSend: undefined }} path={world.path} />);
    world.submit();
    await screen.findByText(/无法开始对话/);
    expect(screen.queryByRole('button', { name: '开始对话' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '关闭创建结果' }));
    expect(screen.queryByText(/已创建 小林/)).toBeNull();
  });

  it('ignores a create receipt after switching clients', async () => {
    const world = await directory();
    const receipt = await world.create.getMockImplementation()!({ name: 'worker' });
    let finish!: () => void;
    world.create.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(receipt); }));
    world.submit();
    const { connection } = await connectContractMock({ scenario: 'success' });
    world.rerender(<Harness chat capabilities={createConnectedGuiCapabilities(connection)} path={world.path} />);
    await act(async () => { finish(); });
    expect(latest?.route?.page).toBe('agent-create');
    expect(screen.queryByText(/已创建 小林/)).toBeNull();
    expect(screen.getByLabelText(/^名字/)).toHaveValue('');
  });

  it('opens the object panel and editor through generated reads without fetching legacy link, PAC or Key data', async () => {
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    await mount([
      { type: 'navigate', page: 'chat' },
      { type: 'shell-panel', subject: { kind: 'agent', agentId: 'worker' } },
    ]);
    const panel = await screen.findByRole('complementary', { name: 'worker' }, { timeout: 5000 });
    await waitFor(() => expect(within(panel).getByRole('button', { name: '编辑资料' })).toBeTruthy());
    expect(within(panel).getByText('/work/worker')).toBeTruthy();

    await act(async () => { fireEvent.click(within(panel).getByRole('button', { name: '编辑资料' })); });
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-edit', agentId: 'worker', tab: 'basics' }));
    expect(screen.queryByRole('complementary', { name: 'worker' })).toBeNull();
    const edit = within(await screen.findByRole('region', { name: /worker/ }));
    await edit.findByRole('tab', { name: '运行' });
    expect(edit.getByRole('heading', { name: '编辑 worker' })).not.toHaveAttribute('tabindex');
    const methods = methodNames(invoke);
    expect(methods.filter((method) => method === 'agent.cell.get')).toHaveLength(3);
    const lists = methods.filter((method) => method === 'agent.list').length;
    expect(lists).toBeGreaterThanOrEqual(2);
    expect(lists).toBeLessThanOrEqual(4);
    expect(methods.filter((method) => /^(?:link|pac|secret|agent\.(?:links?|pac|provider|secret))\./.test(String(method)))).toEqual([]);
  });

  it('opens current run settings from a complete empty library without writing or rereading the library', async () => {
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    const bootstrap = await connectContractMock({
      scenario: 'success',
      cases: { 'agent.library.list': 'no-items' },
    });
    render(<Harness
      chat
      capabilities={createConnectedGuiCapabilities(bootstrap.connection)}
      path={[
        { type: 'navigate', page: 'chat' },
        { type: 'shell-panel', subject: { kind: 'agent', agentId: 'worker' } },
      ]}
    />);

    const panel = within(await screen.findByRole('complementary', { name: 'worker' }));
    await panel.findByRole('button', { name: '编辑资料' });
    fireEvent.click(panel.getByRole('tab', { name: '资料库' }));
    await panel.findByText('暂无资料');
    expect(panel.getByText('请在运行设置中选择资料库。')).toBeVisible();
    const cellReads = () => invoke.mock.calls.filter(([method]) => method === 'agent.cell.get');
    const libraryReads = () => invoke.mock.calls.filter(([method]) => method === 'agent.library.list');
    const workerCellReads = () => cellReads().filter(([, params]) => (params as { readonly name?: unknown }).name === 'worker');
    expect(workerCellReads()).toHaveLength(2);
    expect(libraryReads()).toHaveLength(2);

    fireEvent.click(panel.getByRole('button', { name: '运行设置' }));
    const edit = within(await screen.findByRole('region', { name: '编辑 worker' }));
    expect(await edit.findByRole('tab', { name: '运行' })).toHaveAttribute('aria-selected', 'true');
    expect(latest?.route).toEqual({ page: 'agent-edit', agentId: 'worker', tab: 'members' });
    expect(workerCellReads()).toHaveLength(3);
    expect(libraryReads()).toHaveLength(2);
    expect(invoke.mock.calls.filter(([method]) => ['agent.cell.update', 'agent.start', 'adapter.start'].includes(String(method))))
      .toHaveLength(0);
  });

  it('does not offer or send local management writes for a remote Agent absent from the local registry', async () => {
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    await mount([
      { type: 'navigate', page: 'chat' },
      { type: 'shell-panel', subject: { kind: 'agent', agentId: 'a.remote-worker' } },
    ]);
    expect(screen.queryByRole('switch', { name: '启用' })).toBeNull();
    await waitFor(() => expect(latest?.shell?.panel).toBeNull());
    expect(screen.queryByRole('button', { name: '重命名' })).toBeNull();
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '编辑' })).toBeNull();
    const methods = methodNames(invoke);
    expect(methods).toContain('agent.list');
    expect(methods.filter((method) => /^agent\.(?:start|stop|rename|destroy|create|cell\.update)(?:\.|$)/.test(String(method)))).toEqual([]);
  });

  it.each([
    ['  /work/new-worker  ', '/work/new-worker'],
    ['   ', null],
  ] as const)('creates through the Shell with working directory %j and opens the returned editor', async (value, cwd) => {
    const user = userEvent.setup();
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    await mount([{ type: 'navigate', page: 'chat' }]);
    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.click(screen.getByRole('menuitem', { name: '创建 Agent' }));
    const page = await screen.findByRole('region', { name: '创建 Agent' });
    fireEvent.change(within(page).getByLabelText(/^名字/), { target: { value: 'new-worker' } });
    await user.click(within(page).getByRole('tab', { name: '运行' }));
    fireEvent.change(within(page).getByLabelText('工作目录'), { target: { value } });
    await user.click(within(page).getByRole('button', { name: '创建' }));
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-edit', agentId: 'a.worker' + 'a'.repeat(20), focusTitle: true }));
    const edit = await screen.findByRole('region', { name: '编辑 worker' });
    expect(within(edit).getByRole('heading', { name: '编辑 worker' })).toBeTruthy();
    expect(invoke.mock.calls.filter(([method]) => method === 'agent.create').map(([, params]) => params))
      .toEqual([{ name: 'new-worker', ...(cwd === null ? {} : { cwd }) }]);
  });

  it('moves keyboard focus to the new edit heading after creation and lets the user tab onward', async () => {
    const user = userEvent.setup();
    await mount([{ type: 'navigate', page: 'agent-create' }]);
    const form = await screen.findByRole('region', { name: '创建 Agent' });
    await user.type(within(form).getByLabelText(/^名字/), 'focus-worker');
    within(form).getByRole('button', { name: '创建' }).focus();
    await user.keyboard('{Enter}');

    const page = await screen.findByRole('region', { name: '编辑 worker' });
    const title = within(page).getByRole('heading', { name: '编辑 worker' });
    expect(title).toHaveFocus();
    expect(title).toHaveAttribute('tabindex', '-1');
    await within(page).findByRole('tab', { name: '运行' });
    await user.tab();
    expect(within(page).getByRole('button', { name: '开始对话' })).toHaveFocus();
    await user.tab();
    expect(within(page).getByRole('button', { name: '管理 Agent' })).toHaveFocus();
    await user.tab();
    expect(within(page).getByRole('button', { name: '关闭创建结果' })).toHaveFocus();
    await user.tab();
    const activeTab = within(page).getByRole('tab', { selected: true });
    expect(activeTab).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    const nextTab = within(page).getByRole('tab', { name: '运行', selected: true });
    expect(nextTab).toHaveFocus();
  });

  it('returns from an abandoned create form to the previous chat with no create request', async () => {
    const user = userEvent.setup();
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    await mount([{ type: 'navigate', page: 'chat', conversationId: 'existing-conversation' }]);
    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.click(screen.getByRole('menuitem', { name: '创建 Agent' }));
    const page = await screen.findByRole('region', { name: '创建 Agent' });
    fireEvent.change(within(page).getByLabelText(/^名字/), { target: { value: 'draft-worker' } });
    await user.click(within(page).getByRole('button', { name: /返回/ }));
    expect(latest?.route).toEqual({ page: 'chat', conversationId: 'existing-conversation' });
    expect(screen.queryByRole('region', { name: '创建 Agent' })).toBeNull();
    expect(methodNames(invoke)).not.toContain('agent.create');
  });

  it('keeps the create form and draft on a declared name collision', async () => {
    const user = userEvent.setup();
    const { connection } = await connectContractMock({ scenario: 'success', cases: { 'agent.create': 'name-taken' } });
    const create = vi.spyOn(connection.client.agent, 'create');
    render(<Harness capabilities={createConnectedGuiCapabilities(connection)} path={[{ type: 'navigate', page: 'agent-create' }]} />);
    const page = await screen.findByRole('region', { name: '创建 Agent' });
    const name = within(page).getByLabelText(/^名字/) as HTMLInputElement;
    const responsibility = within(page).getByLabelText('职责') as HTMLTextAreaElement;
    fireEvent.change(name, { target: { value: 'worker' } });
    fireEvent.change(responsibility, { target: { value: 'Review builds.' } });
    await user.click(within(page).getByRole('button', { name: '创建' }));
    await screen.findByText('名称已被占用：本机已有同名 Agent。');
    expect(latest?.route).toEqual({ page: 'agent-create' });
    expect(name.value).toBe('worker');
    expect(responsibility.value).toBe('Review builds.');
    expect(screen.queryByText('已创建 worker')).toBeNull();
    expect(create).toHaveBeenCalledTimes(1);
    fireEvent.change(name, { target: { value: 'renamed' } });
    await user.click(within(page).getByRole('button', { name: '创建' }));
    await within(page).findByText('创建失败');
    expect(create).toHaveBeenLastCalledWith({ name: 'renamed' });
    expect(responsibility.value).toBe('Review builds.');
  });

  it('discards a stale edit read after the backend goes away and a new client remounts the page', async () => {
    const { connection: first } = await connectContractMock({ scenario: 'success' });
    const { connection: second } = await connectContractMock({ scenario: 'success', cases: { 'agent.cell.get': 'unknown-agent' } });
    const previousRead = first.client.agent.cell.get;
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    const oldRead = vi.spyOn(first.client.agent.cell, 'get').mockImplementation(async (params) => {
      const value = await previousRead(params);
      await pending;
      return value;
    });
    const newRead = vi.spyOn(second.client.agent.cell, 'get');
    const path = [{ type: 'navigate', page: 'agent-edit', agentId: 'worker' }] as const;
    const { rerender } = render(<Harness capabilities={createConnectedGuiCapabilities(first)} path={path} />);
    await waitFor(() => expect(oldRead).toHaveBeenCalledTimes(1));
    rerender(<Harness capabilities={{ account: {} }} path={path} />);
    expect(screen.queryByRole('region', { name: /编辑 worker/ })).toBeNull();
    rerender(<Harness capabilities={createConnectedGuiCapabilities(second)} path={path} />);
    await screen.findByText('这个 Agent 已不存在');
    await act(async () => { finish(); await oldRead.mock.results[0]!.value; });
    expect(screen.getByText('这个 Agent 已不存在')).toBeTruthy();
    expect(screen.queryByRole('tab', { name: '运行' })).toBeNull();
    expect(newRead).toHaveBeenCalledExactlyOnceWith({ name: 'worker' });
  });

  it('does not display old edit detail while a replacement client is reading', async () => {
    const { connection: first } = await connectContractMock({ scenario: 'success' });
    const { connection: second } = await connectContractMock({ scenario: 'success', cases: { 'agent.cell.get': 'unknown-agent' } });
    const readCurrent = second.client.agent.cell.get;
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    const newRead = vi.spyOn(second.client.agent.cell, 'get').mockImplementation(async (params) => {
      await pending;
      return readCurrent(params);
    });
    const path = [{ type: 'navigate', page: 'agent-edit', agentId: 'worker' }] as const;
    const { rerender } = render(<Harness capabilities={createConnectedGuiCapabilities(first)} path={path} />);
    await screen.findByRole('tab', { name: '运行' });
    rerender(<Harness capabilities={createConnectedGuiCapabilities(second)} path={path} />);
    try {
      await waitFor(() => expect(newRead).toHaveBeenCalledExactlyOnceWith({ name: 'worker' }));
      expect(screen.queryByRole('tab', { name: '运行' })).toBeNull();
    } finally {
      await act(async () => { finish(); });
    }
    await screen.findByText('这个 Agent 已不存在');
  });

  it('uses only the current client when creating after a client replacement', async () => {
    const user = userEvent.setup();
    const { connection: first } = await connectContractMock({ scenario: 'success' });
    const { connection: second } = await connectContractMock({ scenario: 'success' });
    const oldCreate = vi.spyOn(first.client.agent, 'create');
    const newCreate = vi.spyOn(second.client.agent, 'create');
    const path = [{ type: 'navigate', page: 'agent-create' }] as const;
    const { rerender } = render(<Harness capabilities={createConnectedGuiCapabilities(first)} path={path} />);
    await screen.findByRole('region', { name: '创建 Agent' });
    rerender(<Harness capabilities={createConnectedGuiCapabilities(second)} path={path} />);
    const page = await screen.findByRole('region', { name: '创建 Agent' });
    fireEvent.change(within(page).getByLabelText(/^名字/), { target: { value: 'create-on-new-client' } });
    await user.click(within(page).getByRole('button', { name: '创建' }));
    await waitFor(() => expect(latest?.route).toEqual({ page: 'agent-edit', agentId: 'a.worker' + 'a'.repeat(20), focusTitle: true }));
    expect(oldCreate).not.toHaveBeenCalled();
    expect(newCreate).toHaveBeenCalledExactlyOnceWith({ name: 'create-on-new-client' });
  });

  async function mountEditWithMainMarker(main: boolean | undefined) {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const originalList = connection.client.agent.list.bind(connection.client.agent);
    const list = vi.spyOn(connection.client.agent, 'list').mockImplementation(async (params) => {
      if (main === undefined) throw new Error('directory unavailable');
      const listed = await originalList(params);
      return {
        ...listed,
        agents: listed.agents.map((agent) => {
          if (agent.actor !== 'worker') return agent;
          return { ...agent, main };
        }),
      };
    });
    const capabilities = createConnectedGuiCapabilities(connection);
    render(<Harness capabilities={capabilities} path={[{ type: 'navigate', page: 'agent-edit', agentId: 'worker' }]} />);
    return list;
  }

  it('hides deletion for the main Agent on the edit page', async () => {
    const list = await mountEditWithMainMarker(true);
    const page = await screen.findByRole('region', { name: /worker/ }, { timeout: 5000 });
    await waitFor(() => expect(list).toHaveResolved(), { timeout: 5000 });
    await act(async () => { await Promise.allSettled(list.mock.results.map(result => result.value)); });
    expect(within(page).queryByRole('button', { name: '删除 Agent' })).toBeNull();
  });

  it('hides deletion when the edit page cannot confirm the Agent is ordinary', async () => {
    const list = await mountEditWithMainMarker(undefined);
    const page = await screen.findByRole('region', { name: /worker/ }, { timeout: 5000 });
    await waitFor(() => expect(list).toHaveBeenCalled(), { timeout: 5000 });
    await act(async () => { await Promise.allSettled(list.mock.results.map(result => result.value)); });
    expect(within(page).queryByRole('button', { name: '删除 Agent' })).toBeNull();
  });

  it('deletes from the edit page with the shared dialog and returns to chat', async () => {
    await mountEditWithMainMarker(false);
    const page = await screen.findByRole('region', { name: /worker/ }, { timeout: 5000 });
    const remove = await within(page).findByRole('button', { name: '删除 Agent' }, { timeout: 5000 });
    fireEvent.click(remove);

    const dialog = await screen.findByRole('dialog', { name: /^删除 / });
    await waitFor(() => expect(within(dialog).getByText('解除 1 个')).toBeTruthy());
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '删除 Agent' })); });

    await waitFor(() => expect(latest?.route).toEqual({ page: 'chat' }));
  });
});
