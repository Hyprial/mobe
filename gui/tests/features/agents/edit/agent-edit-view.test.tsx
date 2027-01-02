/**
 * GUI rework P2 (2026-12-09; P2-plan §1.1–§1.6, §2.1, F §9.1–§9.8): the Agent edit page view.
 * The page has exactly one back control (the shell's), no button named like a shell control, controls whose
 * action is missing are not rendered, the review sheet replaces the tabs, a conflict or unknown outcome offers
 * only 「刷新」, and the create button waits for a name. The view is fed view models directly; no daemon.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState, type ReactNode } from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';

import { DomainError, HttpTransport, TransportError } from '../../../../src/client';
import { createGeneratedClient } from '../../../../src/client/generated';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';
import { ShellLayoutContext } from '../../../../src/components/shell';
import { AgentEditView } from '../../../../src/features/agents/impl/edit/AgentEditView';
import {
  buildAgentEditViewModel,
  type AgentEditActions,
  type AgentEditSource,
  type AgentEditViewModel,
} from '../../../../src/features/agents/impl/edit/agent-edit-view-model';
import { draftFromCell, emptyDraft, setResponsibility, type CellDocument } from '../../../../src/features/agents/impl/edit/cell-draft';

const diagnostics = {
  method: 'user.provider.models', requestId: 'request-1', status: 503, dispatch: 'dispatched' as const,
  catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 1,
};

const SHELL_NAMES = /^(新建|返回|返回对话|设备|动态|我的账号)$/;

function cell(): CellDocument {
  return {
    cellId: 'c.1',
    revision: 4,
    members: [
      { ref: 'lead', role: 'harness' },
      { ref: 'helper', role: 'harness' },
      { ref: 'lark', role: 'adapter' },
    ],
    params: {
      'cell.members': { lead: { kind: 'claude', model: 'opus' }, helper: { kind: 'codex' }, lark: { adapter: 'lark-research' } },
      'cell.entry': 'lead',
      'cell.connections': [{ from: 'lead', on: 'user', to: 'lark' }],
      responsibility: '整理周报',
    },
  };
}

function model(overrides: Partial<AgentEditSource> = {}): AgentEditViewModel {
  const base = cell();
  return buildAgentEditViewModel({
    mode: { kind: 'edit', agentId: 'research' },
    status: 'ready',
    tab: 'basics',
    base,
    snapshot: null,
    draft: draftFromCell(base),
    agentId: 'research',
    displayName: 'Research',
    baseDisplayName: 'Research',
    look: { shape: 'bean', hue: 'blue' },
    baseLook: { shape: 'bean', hue: 'blue' },
    image: null,
    ownerName: 'Alice',
    responsibilitySupported: true,
    readOnlyStructure: false,
    adapters: [{ adapterId: 'lark-research', name: 'Research 机器人', agent: 'research', online: true }],
    routes: {},
    cwd: '~/work/research',
    startAfterCreate: true,
    runState: '已停止',
    editor: null,
    review: false,
    publish: { state: 'idle' },
    ...overrides,
  });
}

function actions(overrides: Partial<AgentEditActions> = {}): AgentEditActions {
  return {
    providerTools: { inspect: async ({ tool }) => ({ tool, state: 'installed', service: 'running', version: '0.1.6569',
      automatic: false, compatibility: 'supported', platform: 'Darwin/arm64' }) },
    onTab: vi.fn(),
    onName: vi.fn(),
    onOpenMember: vi.fn(),
    onSetAdapter: vi.fn(),
    onRemoveMember: vi.fn(),
    onSetEntry: vi.fn(),
    onAddConnection: vi.fn(),
    onOpenConnection: vi.fn(),
    onEditConnection: vi.fn(),
    onRemoveConnection: vi.fn(),
    onCloseEditor: vi.fn(),
    onBackToEdit: vi.fn(),
    onRefresh: vi.fn(),
    onRetry: vi.fn(),
    ...overrides,
  };
}

function inShell(node: ReactNode) {
  return render(
    <ShellLayoutContext.Provider value={{ compact: false, back: () => undefined, backLabel: '返回对话' }}>{node}</ShellLayoutContext.Provider>,
  );
}

function pageButtonNames(): string[] {
  return screen.getAllByRole('button').map((button) => button.getAttribute('aria-label') ?? button.textContent ?? '');
}

describe('AgentEditView', () => {
  it('lets the phone footer wrap controls before wrapping their short labels', () => {
    const css = readFileSync(resolve(import.meta.dirname, '../../../../src/features/agents/impl/edit/agent-edit.css'), 'utf8');
    expect(css).toMatch(/\.agent-edit__footer > \*\s*\{[^}]*flex: 1 1 auto/);
  });

  it('opens the trial shortcut only on demand', () => {
    const onTryChat = vi.fn();
    inShell(<AgentEditView model={model()} actions={actions({ onTryChat })} />);
    expect(onTryChat).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '试聊' }));
    expect(onTryChat).toHaveBeenCalledOnce();
  });

  it('explains the identity and harness relationship in the identity block', () => {
    inShell(<AgentEditView model={model()} actions={actions()} />);
    expect(screen.getByText('Agent 是一个身份，记忆和对话属于 Agent；harness 是它运行的 AI 程序，可以换，也可以有多个。')).toBeInTheDocument();
  });
  beforeAll(() => {
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
  });

  it('shows the entry chooser with no selection when several harnesses have no valid entry', () => {
    const base = cell();
    inShell(<AgentEditView model={model({ tab: 'members', draft: { ...draftFromCell(base), entry: 'missing' } })} actions={actions()} />);
    expect(screen.getByRole('combobox', { name: '入口成员' }).textContent).toBe('选择入口成员');
    expect(screen.queryByText('harness · 入口')).toBeNull();
  });

  it('renders a read-only flow row without its editor or add button', () => {
    inShell(<AgentEditView model={model({ tab: 'flow', editor: { kind: 'connection', index: 0 } })} actions={actions({
      onAddConnection: undefined, onOpenConnection: undefined, onEditConnection: undefined, onRemoveConnection: undefined,
    })} />);
    expect(screen.getByText(/lead → lark/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /lead → lark|添加连接/ })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
  it('draws one back control from the shell and no page button with a shell name', () => {
    inShell(
      <AgentEditView
        model={model()}
        actions={actions({ onReview: vi.fn(), onDiscard: vi.fn(), onDelete: vi.fn(), onChangeAvatar: vi.fn() })}
      />,
    );
    expect(screen.getByRole('heading', { name: '编辑 Research' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '返回对话' })).toHaveLength(1);
    const pageNames = pageButtonNames().filter((name) => name !== '返回对话');
    expect(pageNames.filter((name) => SHELL_NAMES.test(name.trim()))).toEqual([]);
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['身份', '运行', '平台接入']);
    expect(screen.getByRole('button', { name: '检查并发布' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '删除 Agent' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '更换头像' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '放弃改动' })).toBeNull();
    expect(screen.getByText('各页的改动一起检查、一起发布（cell 当前版本 r4）。')).toBeInTheDocument();
  });

  it.each(['Authorization: Bearer private-canary', 'exit 1\nlogin=private-canary', 'private-canary'])(
    'keeps the same binding across the platform and model tabs without rendering raw runtime errors (%#)',
    (lastError) => {
      const base = cell();
      const draft = draftFromCell(base);
      const onReview = vi.fn();
      function Settings() {
        const [tab, onTab] = useState<AgentEditSource['tab']>('flow');
        const [editor, setEditor] = useState<AgentEditSource['editor']>(null);
        const data = model({
          base, draft, tab, editor,
          snapshot: { members: [{ name: 'lead', role: 'harness', phase: 'failed', running: false, lastError }] } as never,
        });
        return <AgentEditView model={data} actions={actions({
          onTab, onReview, onOpenMember: ref => setEditor({ kind: 'member', ref }),
        })} />;
      }
      inShell(<Settings />);
      expect(screen.getByText('Research 机器人 · 默认路由')).toBeVisible();
      expect(screen.queryByText(/Claude Code · opus/)).toBeNull();
      expect(document.body.innerHTML).not.toContain('private-canary');
      fireEvent.click(screen.getByRole('tab', { name: '运行' }));
      expect(screen.getByText(/Claude Code · opus/)).toBeVisible();
      expect(screen.getByText('网关账号（所有 Agent 共用）')).toBeVisible();
      expect(screen.getByText('失败')).toBeVisible();
      expect(document.body.innerHTML).not.toContain('private-canary');
      fireEvent.click(screen.getByRole('button', { name: /附加 harness · lead/ }));
      const dialog = screen.getByRole('dialog', { name: 'lead · harness' });
      expect(within(dialog).getByText(/失败/)).toBeVisible();
      expect(document.body.innerHTML).not.toContain('private-canary');
      expect(onReview).not.toHaveBeenCalled();
    },
  );

  it('leaves out every control whose action is missing', () => {
    inShell(<AgentEditView model={model({ tab: 'members' })} actions={actions()} />);
    expect(screen.queryByRole('button', { name: '检查并发布' })).toBeNull();
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '＋ 添加 harness' })).toBeNull();
    expect(screen.queryByText(/不能直接复用其他 Agent 的 harness/)).toBeNull();
    expect(screen.queryByRole('button', { name: '＋ 添加平台接入' })).toBeNull();
  });

  it('F16.09 #3458 explains which parts of a harness can be reused before creation', () => {
    const draft = draftFromCell({ ...cell(), members: [{ ref: 'helper', role: 'harness' }], params: {} });
    const view = model({ mode: { kind: 'create' }, base: null, agentId: null, draft, tab: 'members' });
    inShell(<AgentEditView model={view} actions={actions()} />);
    expect(screen.getByText(/创建后会列出默认 harness.*无需再为默认 harness 选模型/)).toBeInTheDocument();
    expect(screen.getByText('默认 harness')).toBeInTheDocument();
    expect(screen.getByText(/可以使用本机已安装的工具和已接入的模型账号/)).toHaveTextContent('不能直接复用其他 Agent 的 harness 配置或会话');
    expect(screen.queryByLabelText('入口成员')).toBeNull();
  });

  it('distinguishes the registered Agent from its entry without changing the address passed to the editor', () => {
    const uri = 'agent:team:node:a.research';
    const base = { ...cell(), members: [{ ref: uri, role: 'harness' }, ...cell().members] };
    const onOpenMember = vi.fn();
    const view = model({
      tab: 'members', base, draft: draftFromCell(base),
      agentDirectory: [{
        actor: 'research', uri, agentId: 'a.research', displayName: 'Research', owner: 'team', host: 'node',
        provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
        runState: { runtime: 'offline' }, cwd: null, homeMtimeMs: null, createdAtMs: null,
        hasLastSessionId: null, lastActiveAtMs: null,
      }],
    });
    inShell(<AgentEditView model={view} actions={actions({ onOpenMember })} />);
    const self = screen.getByRole('button', { name: /默认 harness.*非入口/ });
    fireEvent.click(self);
    expect(onOpenMember).toHaveBeenCalledWith(uri);
    expect(screen.getByRole('button', { name: /附加 harness · 入口\s*附加 harness · lead/ })).toBeInTheDocument();
    expect(screen.queryByText(uri)).toBeNull();
  });

  it('shows members with runtime words and opens the member editor', () => {
    const onOpenMember = vi.fn();
    inShell(<AgentEditView model={model({ tab: 'members' })} actions={actions({ onOpenMember, onAddHarness: vi.fn(), onAddAdapter: vi.fn() })} />);
    const lead = screen.getByRole('button', { name: /附加 harness · 入口\s*附加 harness · lead\s*Claude Code · opus/ });
    fireEvent.click(lead);
    expect(onOpenMember).toHaveBeenCalledWith('lead');
    expect(screen.getByRole('button', { name: /^附加 harness附加 harness · helper\s*Codex · 未选模型/ })).toBeInTheDocument();
    expect(screen.getAllByText('未创建')).toHaveLength(2);
    expect(screen.getByRole('button', { name: '＋ 添加 harness' })).toBeInTheDocument();
    expect(screen.getByLabelText('入口成员')).toBeInTheDocument();
  });

  it('shows a harness without a runtime snapshot as 未创建 in its member dialog', () => {
    inShell(<AgentEditView model={model({ tab: 'members', snapshot: null, runState: null, editor: { kind: 'member', ref: 'lead' } })} actions={actions()} />);
    const dialog = screen.getByRole('dialog', { name: 'lead · harness' });
    expect(within(dialog).getByText('状态')).toBeInTheDocument();
    expect(within(dialog).getByText('未创建')).toBeInTheDocument();
    expect(within(dialog).queryByText(/就绪|运行中|已停止/)).toBeNull();
  });

  it('keeps the owner user agent from adding or removing harness members', () => {
    inShell(
      <AgentEditView
        model={model({ tab: 'members', readOnlyStructure: true, editor: { kind: 'member', ref: 'lead' } })}
        actions={actions({ onAddHarness: vi.fn(), onSetHarnessKind: vi.fn() })}
      />,
    );
    expect(screen.queryByRole('button', { name: '＋ 添加 harness' })).toBeNull();
    expect(screen.queryByText(/不能直接复用其他 Agent 的 harness/)).toBeNull();
    const dialog = screen.getByRole('dialog', { name: 'lead · harness' });
    expect(within(dialog).queryByRole('button', { name: '移除成员' })).toBeNull();
    expect(within(dialog).getByText('Claude Code')).toBeInTheDocument();
  });

  it('shows no deny count when the view model gives none', () => {
    const shown = model({ tab: 'members', editor: { kind: 'member', ref: 'lead' } });
    const editor = shown.editor;
    if (editor?.kind !== 'harness') throw new Error('expected a harness editor');
    inShell(<AgentEditView model={{ ...shown, editor: { ...editor, allow: 2, deny: null } }} actions={actions()} />);
    const dialog = screen.getByRole('dialog', { name: 'lead · harness' });
    expect(within(dialog).getByText('allow 2 条')).toBeInTheDocument();
    expect(within(dialog).queryByText(/deny/)).toBeNull();
  });

  it('removes a harness member from its editor', () => {
    const onRemoveMember = vi.fn();
    inShell(<AgentEditView model={model({ tab: 'members', editor: { kind: 'member', ref: 'helper' } })} actions={actions({ onRemoveMember })} />);
    const dialog = screen.getByRole('dialog', { name: 'helper · harness' });
    expect(within(dialog).getByText('allow / deny 未声明')).toBeInTheDocument();
    expect(within(dialog).getByText('未选模型')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '移除成员' }));
    expect(onRemoveMember).toHaveBeenCalledWith('helper');
  });

  it('replaces the tabs with the review sheet and publishes from it', () => {
    const onPublish = vi.fn();
    const draft = setResponsibility(draftFromCell(cell()), '写日报');
    inShell(<AgentEditView model={model({ review: true, draft })} actions={actions({ onPublish })} />);
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.getByRole('heading', { name: '发布前确认' })).toBeInTheDocument();
    expect(screen.getByText('整理周报 → 写日报')).toBeInTheDocument();
    expect(screen.getByText(/当前 cell 版本为 r4/)).toBeInTheDocument();
    expect(screen.queryByText(/r4 → r5/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '发布' }));
    expect(onPublish).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '返回修改' })).toBeInTheDocument();
  });

  it('shows the observed directory and cell revision for an unknown start result', () => {
    inShell(<AgentEditView model={model({
      review: true,
      publish: { state: 'unknown', message: '启动结果待核实。' },
      observedCwd: '/work/new',
      observedCell: cell(),
    })} actions={actions()} />);
    expect(screen.getByRole('alert')).toHaveTextContent('启动结果待核实');
    expect(screen.getByRole('alert')).toHaveTextContent('启动结果待核实。');
    expect(screen.getByRole('alert')).toHaveTextContent('已回读目录：/work/new，cell 版本：r4。');
  });

  it.each([
    ['新目录已保存，启动失败', '新目录 /work/new 已保留，但启动失败：daemon failed'],
    ['会话恢复失败，已恢复原目录', '会话恢复失败，已恢复原目录：/work/old'],
  ])('shows a distinct visible state for %s', (title, message) => {
    inShell(<AgentEditView model={model({ review: true, publish: { state: 'unknown', message } })} actions={actions()} />);
    expect(screen.getByRole('alert')).toHaveTextContent(title);
    expect(screen.getByRole('alert')).toHaveTextContent(message);
  });

  it('asks once on a confirmed old model request refusal and preserves the selected harness', async () => {
    const sent: unknown[] = [];
    const client = createGeneratedClient(new HttpTransport({
      baseUrl: 'http://127.0.0.1:47831/', token: 'test',
      fetch: async (_input, init) => {
        const params = JSON.parse(String(init?.body));
        sent.push(params);
        const receipt = { schemaVersion: 1, method: 'user.provider.models', requestId: 'req' };
        if (params.connectOnly) return Response.json({ ...receipt, ok: false, code: 'INVALID_ARGUMENT',
          dispatch: 'not-dispatched', message: 'private diagnostic' }, { status: 400 });
        return Response.json({ ...receipt, ok: true, dispatch: 'dispatched',
          result: { models: [{ kind: 'group', id: 'group/one', name: 'One' }] } });
      },
    }));
    const { readModelChoices } = createAgentPorts({ client, methodAccess: () => ({ available: true }) }).model;
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({ tool, service: 'running', state: 'installed' }));
    const onSetModel = vi.fn();
    const onPublish = vi.fn();
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'codex', model: '' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel, onPublish, readModelChoices, providerTools: { inspect } })} />);
    const dialog = within(screen.getByRole('dialog'));
    const open = () => fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    const approval = () => dialog.findByRole('button', { name: '允许并读取模型' });
    const strict = { harness: 'codex', connectOnly: true };
    open();
    const stale = await approval();
    expect(document.body).toHaveTextContent('后台未接受这次读取参数，请核对客户端与后台版本');
    expect(document.body).not.toHaveTextContent('private diagnostic');
    expect(sent).toEqual([strict]);
    fireEvent.keyDown(stale, { key: 'Escape' });
    fireEvent.click(stale);
    open();
    const allow = await approval();
    expect(sent).toEqual([strict, strict]);
    fireEvent.click(allow);
    fireEvent.click(allow);
    expect(await dialog.findByText('group/one')).toBeVisible();
    expect(sent).toEqual([strict, strict, { harness: 'codex' }]);
    expect(onSetModel).not.toHaveBeenCalled();
    expect(onPublish).not.toHaveBeenCalled();
  });

  it('checks Codex and Magpie before a model read that may register the service, and drops consent on close', async () => {
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({ tool, service: tool === 'magpie' ? 'unregistered' : 'on-demand',
      version: tool === 'magpie' ? '0.1.6569' : '0.174.0', state: 'installed', compatibility: 'unknown' }));
    const readModelChoices = vi.fn().mockResolvedValue({ models: [{ kind: 'group', id: 'group/one', name: 'One' }] });
    const onSetModel = vi.fn();
    const onPublish = vi.fn();
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'codex', model: '' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel, onPublish, readModelChoices, providerTools: { inspect } })} />);
    const dialog = within(screen.getByRole('dialog'));
    const open = () => fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    const approval = () => dialog.findByRole('button', { name: '允许并读取模型' });
    expect(inspect).not.toHaveBeenCalled();
    open();
    expect(await approval()).toBeVisible();
    expect(inspect.mock.calls.map(([input]) => input.tool)).toEqual(['magpie', 'codex']);
    expect(dialog.getByText(/服务未注册/)).toBeVisible();
    expect(dialog.getByText(/Codex 0.174.0/)).toBeVisible();
    expect(dialog.queryByRole('searchbox')).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '重新检查' }));
    expect(await approval()).toBeVisible();
    expect(inspect.mock.calls.map(([input]) => input.tool)).toEqual(['magpie', 'codex', 'magpie', 'codex']);
    expect(readModelChoices).not.toHaveBeenCalled();
    fireEvent.keyDown(await approval(), { key: 'Escape' });
    expect(dialog.getByRole('button', { name: '选择模型' })).toHaveFocus();
    expect(readModelChoices).not.toHaveBeenCalled();
    open();
    fireEvent.click(await approval());
    expect(await dialog.findByText('group/one')).toBeVisible();
    expect(readModelChoices).toHaveBeenCalledTimes(1);
    expect(onSetModel).not.toHaveBeenCalled();
    expect(onPublish).not.toHaveBeenCalled();
  });

  it('drops pending consent when the harness changes and refuses an unverified gateway on retry', async () => {
    const inspect = vi.fn().mockImplementation(async ({ tool }) => ({
      tool, service: tool === 'magpie' ? 'stopped' : 'on-demand',
      state: tool === 'codex' ? 'missing' : 'installed', version: '0.1.6569', compatibility: 'unknown',
    }));
    const read = vi.fn().mockRejectedValue(new DomainError('SERVICE_UNAVAILABLE', 'private',
      { reason: 'gateway-identity' }, diagnostics));
    const onSetModel = vi.fn();
    const controls = actions({ onSetModel, providerTools: { inspect }, readModelChoices: read });
    const mount = (harness: 'codex' | 'pi') =>
      <ShellLayoutContext.Provider value={{ compact: false, back: () => undefined, backLabel: '返回对话' }}>
        <AgentEditView model={model({
          tab: 'members', editor: { kind: 'member', ref: 'lead' },
          modelEditor: { selection: { harness, model: '' }, active: null, saveBlocked: null },
        })} actions={controls} />
      </ShellLayoutContext.Provider>;
    const { rerender } = render(mount('codex'));
    const open = () => fireEvent.click(screen.getByRole('button', { name: '选择模型' }));
    const approve = () => screen.findByRole('button', { name: '允许并读取模型' });
    open();
    expect(await screen.findByText('Codex 未安装')).toBeVisible();
    const stale = await approve();
    rerender(mount('pi'));
    expect(stale).not.toBeInTheDocument();
    fireEvent.click(stale);
    open();
    expect(await screen.findByText('Pi 0.1.6569')).toBeVisible();
    expect(read).not.toHaveBeenCalled();
    fireEvent.click(await approve());
    expect(await screen.findByText(/本机模型网关的身份核对失败/)).toBeVisible();
    expect(screen.queryByText(/private/)).toBeNull();
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0]).toBe('pi');
    fireEvent.click(screen.getByText('重试'));
    expect(await approve()).toBeVisible();
    expect(read).toHaveBeenCalledTimes(1);
    expect(onSetModel).not.toHaveBeenCalled();
  });

  it('keeps stale models out of the chooser when the new connection needs permission', async () => {
    const view = model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'codex', model: '' }, active: null, saveBlocked: null },
    });
    const read = vi.fn().mockResolvedValue({ models: [{ kind: 'group', id: 'group/old', name: 'Old' }] });
    const nextRead = vi.fn().mockResolvedValue({ models: [] });
    const mount = (props: Partial<AgentEditActions>) =>
      <ShellLayoutContext.Provider value={{ compact: false, back: () => undefined, backLabel: '返回对话' }}>
        <AgentEditView model={view} actions={actions({ onSetModel: vi.fn(), ...props })} />
      </ShellLayoutContext.Provider>;
    const { rerender } = render(mount({ readModelChoices: read }));
    fireEvent.click(screen.getByRole('button', { name: '选择模型' }));
    expect(await screen.findByText('group/old')).toBeVisible();
    rerender(mount({ readModelChoices: nextRead, providerTools: undefined }));
    expect(await screen.findByRole('button', { name: '允许并读取模型' })).toBeVisible();
    expect(screen.queryByRole('button', { name: '刷新模型' })).toBeNull();
    expect(nextRead).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '允许并读取模型' }));
    expect(screen.queryByText('group/old')).toBeNull();
    expect(await screen.findByText('当前引擎没有可用模型。')).toBeVisible();
  });

  it('chooses a listed decision model and keeps the current binding visible while editing Jev', async () => {
    const onSetModel = vi.fn();
    inShell(<AgentEditView model={model({
      tab: 'members',
      editor: { kind: 'member', ref: 'lead' },
      modelEditor: {
        selection: { harness: 'jev', model: '' },
        active: { harness: 'pi', model: 'group/previous' },
        saveBlocked: null,
      },
    })} actions={actions({ onSetHarnessKind: vi.fn(), onSetModel,
      readModelChoices: vi.fn(async () => ({ models: [{ kind: 'model' as const, id: 'typesafe/jev-latest', name: 'Jev', provider: 'typesafe', label: 'TypeSafe' }] })),
    })} />);
    const dialog = within(screen.getByRole('dialog', { name: 'lead · harness' }));
    expect(dialog.queryByRole('textbox', { name: '模型 ID' })).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    fireEvent.click(await dialog.findByRole('button', { name: /typesafe\/jev-latest/ }));
    expect(onSetModel).toHaveBeenCalledWith('lead', 'typesafe/jev-latest');
    expect(dialog.getByText('当前绑定 · Pi · group/previous')).toBeInTheDocument();
    expect(dialog.queryByRole('combobox', { name: '运行方式' })).toBeNull();
    expect(dialog.queryByText('在终端打开')).toBeNull();
  });

  it('filters by complete model ID and selects a group without editing a service or publishing', async () => {
    const onSetModel = vi.fn();
    const onPublish = vi.fn();
    const onOpenDevice = vi.fn();
    const readModelChoices = vi.fn(async () => ({ models: [
      { kind: 'group' as const, id: 'auto/demo', name: 'Demo' },
      { kind: 'model' as const, id: 'one/demo', name: 'Demo', provider: 'one', label: 'One', context: 8192 },
      { kind: 'model' as const, id: 'two/demo', name: 'Demo', provider: 'two', label: 'Two' },
    ] }));
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'pi', model: '' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel, readModelChoices, onOpenDevice, onPublish })} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(readModelChoices).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    expect(await dialog.findByText('one/demo')).toBeVisible();
    expect(dialog.getByText('上下文 8,192')).toBeVisible();
    const search = dialog.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'auto/' } });
    expect(dialog.queryByText('one/demo')).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: /auto\/demo/ }));
    expect(onSetModel).toHaveBeenCalledWith('lead', 'auto/demo');
    expect(dialog.queryByRole('textbox')).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '去配置模型服务商' }));
    expect(onOpenDevice).toHaveBeenCalledOnce();
    expect(onPublish).not.toHaveBeenCalled();
  });

  it('F16.09 keeps failed, empty and stale catalogs separate and never posts a typed query', async () => {
    const onSetModel = vi.fn();
    const readModelChoices = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ models: [] })
      .mockResolvedValueOnce({ models: [{ kind: 'group', id: 'group/new', name: 'New' }] });
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'pi', model: 'group/old' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel, readModelChoices })} />);
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: /切换模型/ }));
    expect(await dialog.findByText('模型目录读取失败：请求失败。')).toBeVisible();
    fireEvent.click(dialog.getByText('重试'));
    expect(await dialog.findByText('当前引擎没有可用模型。')).toBeVisible();
    fireEvent.click(dialog.getByText('刷新模型'));
    expect(await dialog.findByText(/当前选择已不在/)).toBeVisible();
    expect(dialog.getByText(/目录不代表模型服务在线/)).toBeVisible();
    const search = dialog.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'arbitrary' } });
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(dialog.getByText('没有匹配的模型')).toBeVisible();
    fireEvent.keyDown(search, { key: 'Escape' });
    expect(onSetModel).not.toHaveBeenCalled();
    expect(dialog.getByRole('button', { name: /切换模型/ })).toHaveFocus();
  });

  it.each([
    ['gateway-timeout', '模型网关未及时响应'],
    ['authorization-rejected', 'Magpie 拒绝了访问请求，请核对本机网关的访问权限'],
    ['management-unavailable', '无法核对 Magpie 管理密钥，请检查本机的管理授权'],
    ['gateway-offline', '模型网关没有运行'],
    ['directory-invalid', '模型网关返回的目录格式无法识别'],
    ['unknown', '模型服务返回了未登记的错误'],
  ])('names the daemon reason %s and retries the same read', async (reason, text) => {
    const refusal = new DomainError('SERVICE_UNAVAILABLE', 'private diagnostic', { reason }, diagnostics);
    const readModelChoices = vi.fn().mockRejectedValueOnce(refusal)
      .mockResolvedValueOnce({ models: [{ kind: 'group', id: 'group/new', name: 'New' }], partial: true });
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'codex', model: '' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel: vi.fn(), readModelChoices })} />);
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    const alert = await dialog.findByRole('alert');
    expect(alert).toHaveTextContent(`模型目录读取失败：${text}（${reason}）。`);
    expect(alert).not.toHaveTextContent('private diagnostic');
    if (reason === 'authorization-rejected') expect(alert).not.toHaveTextContent('管理密钥');
    expect(readModelChoices).toHaveBeenCalledTimes(1);
    fireEvent.click(dialog.getByRole('button', { name: '重试' }));
    expect(await dialog.findByText('group/new')).toBeVisible();
    expect(dialog.getByText('部分服务商或模型的数据格式不符，已跳过。')).toBeVisible();
    expect(readModelChoices).toHaveBeenCalledTimes(2);
    expect(readModelChoices).toHaveBeenLastCalledWith('codex', expect.any(AbortSignal));
  });

  it('names other codes, transport timeouts and a malformed catalog separately', async () => {
    const readModelChoices = vi.fn()
      .mockRejectedValueOnce(new DomainError('TARGET_NOT_FOUND', 'gone', undefined, diagnostics))
      .mockRejectedValueOnce(new TransportError('timeout', 'REQUEST_TIMEOUT', 'slow', diagnostics))
      .mockResolvedValueOnce({ models: [{ kind: 'model', id: 'no-provider', name: 'Bad' }] });
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEditor: { selection: { harness: 'pi', model: '' }, active: null, saveBlocked: null },
    })} actions={actions({ onSetModel: vi.fn(), readModelChoices })} />);
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: '选择模型' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('请求被拒绝（TARGET_NOT_FOUND）');
    fireEvent.click(dialog.getByRole('button', { name: '重试' }));
    expect(await dialog.findByText(/请求超时，模型网关可能响应较慢（REQUEST_TIMEOUT）/)).toBeVisible();
    fireEvent.click(dialog.getByRole('button', { name: '重试' }));
    expect(await dialog.findByText('模型目录读取失败：目录数据格式不符。')).toBeVisible();
  });

  it('disables the publish button and explains an unavailable Cell', () => {
    const onPublish = vi.fn();
    inShell(<AgentEditView model={model({
      review: true,
      modelEdits: { lead: { harness: 'pi', model: 'group/work' } },
      modelSaveBlocked: 'Cell 尚未就绪',
    })} actions={actions({ onPublish })} />);
    expect(screen.getByRole('status')).toHaveTextContent('Cell 尚未就绪');
    const button = screen.getByRole('button', { name: '发布' });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onPublish).not.toHaveBeenCalled();
  });

  it('says there is nothing to publish without a button named 返回', () => {
    inShell(<AgentEditView model={model({ review: true })} actions={actions({ onPublish: vi.fn() })} />);
    expect(screen.getByRole('heading', { name: '没有改动' })).toBeInTheDocument();
    expect(screen.getByText('草稿和 cell 当前版本 r4 一样，不需要发布。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发布' })).toBeNull();
    expect(screen.queryByRole('button', { name: '返回' })).toBeNull();
  });

  it.each([
    [{ state: 'conflict', current: 7 } as const, '发布失败：cell 已是 r7。刷新后草稿还在，请重新确认。'],
    [{ state: 'unknown' } as const, '请求已发出但没有收到结果，不会自动重发。刷新后核对 cell 当前版本。'],
  ])('offers only 刷新 after %o', (publish, text) => {
    const onRefresh = vi.fn();
    const draft = setResponsibility(draftFromCell(cell()), '写日报');
    inShell(<AgentEditView model={model({ review: true, draft, publish })} actions={actions({ onPublish: vi.fn(), onRefresh })} />);
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发布' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('shows both recovery exits for a verified retryable model request, not ordinary publish', () => {
    const onRetryModel = vi.fn();
    const onAbandonModel = vi.fn();
    inShell(<AgentEditView model={model({
      review: true, publish: { state: 'unknown', message: '未查到原请求，可以用同一请求重试。', modelRetry: true },
      modelEdits: { lead: { harness: 'pi', model: 'group/work' } },
    })} actions={actions({ onRetryModel, onAbandonModel, onPublish: vi.fn() })} />);
    expect(screen.getByRole('alert').textContent).toContain('未查到原请求');
    expect(screen.queryByRole('button', { name: '发布' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '用同一请求重试' }));
    fireEvent.click(screen.getByRole('button', { name: '放弃并返回修改' }));
    expect(onRetryModel).toHaveBeenCalledTimes(1);
    expect(onAbandonModel).toHaveBeenCalledTimes(1);
  });

  it('shows the command that opens a member terminal and offers no run mode', () => {
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      agentDirectory: [{
        actor: 'research', uri: 'agent:team:node:research', agentId: 'a.research', displayName: 'Research', owner: 'team',
        host: 'node', provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
        runState: { runtime: 'offline' }, cwd: null, homeMtimeMs: null, createdAtMs: null,
        hasLastSessionId: null, lastActiveAtMs: null, main: false,
      }],
    })} actions={actions({ onSetModel: vi.fn() })} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('mobe agent tui attach research --member lead')).toBeInTheDocument();
    expect(dialog.queryByRole('combobox', { name: '运行方式' })).toBeNull();
  });

  it('tells the user what a blocked member waits for and which command opens it', () => {
    const terminal = { status: 'blocked', statusKind: 'permission', statusSinceMs: null, waitingForTurnEnd: false };
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      snapshot: { members: [{ name: 'lead', role: 'harness', phase: 'ready', running: true, lastError: null, terminal }] } as never,
      agentDirectory: [{
        actor: 'research', uri: 'agent:team:node:research', agentId: 'a.research', displayName: 'Research', owner: 'team',
        host: 'node', provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
        runState: { runtime: 'online' }, cwd: null, homeMtimeMs: null, createdAtMs: null,
        hasLastSessionId: null, lastActiveAtMs: null, main: false,
      }],
    })} actions={actions({ onSetHarnessKind: vi.fn(), onSetModel: vi.fn() })} />);
    const notice = within(screen.getByRole('dialog')).getByRole('status');
    expect(notice.textContent).toBe('等你确认权限。请在运行它的电脑上执行 mobe agent tui attach research --member lead');
  });

  it.each([
    ['trust', '等你在终端里确认是否信任这个文件夹', true],
    ['silent', '还没到输入框，可能在等你确认，请打开终端看看', true],
    ['starting', '正在启动', false],
  ])('never calls a member ready before its input box: %s', (statusKind, text, notice) => {
    const terminal = { status: null, statusKind, statusSinceMs: null, waitingForTurnEnd: false };
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      snapshot: { members: [{ name: 'lead', role: 'harness', phase: 'ready', running: true, lastError: null, terminal }] } as never,
    })} actions={actions({ onSetHarnessKind: vi.fn(), onSetModel: vi.fn() })} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(text, { selector: 'dd' })).toBeInTheDocument();
    expect(dialog.queryByText('就绪')).toBeNull();
    expect(dialog.queryByRole('status')?.textContent).toBe(notice ? `${text}。请到运行它的电脑上处理。` : undefined);
  });

  it('says when new settings take effect without asking the user for anything', () => {
    const terminal = { status: 'working', statusKind: null, statusSinceMs: null, waitingForTurnEnd: true };
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      snapshot: { members: [{ name: 'lead', role: 'harness', phase: 'in-turn', running: true, lastError: null, terminal }] } as never,
    })} actions={actions({ onSetHarnessKind: vi.fn(), onSetModel: vi.fn() })} />);
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('新设置在这一轮结束后生效，到时程序会重新启动', { selector: 'dd' })).toBeInTheDocument();
    expect(dialog.queryByRole('status')).toBeNull();
  });

  it('lists the draft model selection before publish without altering the current binding', () => {
    inShell(<AgentEditView model={model({
      tab: 'members', editor: { kind: 'member', ref: 'lead' },
      modelEdits: { lead: { harness: 'pi', model: 'group/work' } },
      modelEditor: {
        selection: { harness: 'pi', model: 'group/work' },
        active: { harness: 'claude', model: 'opus' },
        saveBlocked: null,
      },
    })} actions={actions({ onSetModel: vi.fn() })} />);
    expect(screen.getByText('Pi · group/work')).toBeInTheDocument();
    expect(within(screen.getByRole('dialog')).getByText('当前绑定 · Claude Code · opus')).toBeInTheDocument();
  });

  it('waits for a name before 创建 and shows create-only run fields', () => {
    const onCreate = vi.fn();
    const create = (displayName: string) => model({
      mode: { kind: 'create' }, base: null, agentId: null, draft: emptyDraft(), displayName, baseDisplayName: null, baseLook: null, cwd: '', tab: 'run',
    });
    const { rerender } = inShell(<AgentEditView model={create('')} actions={actions({ onCreate, onCwd: vi.fn(), onStartAfterCreate: vi.fn() })} />);
    expect(screen.getByRole('heading', { name: '创建 Agent' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '创建' })).toBeDisabled();
    expect(screen.getByLabelText('工作目录')).toHaveAttribute('placeholder', '留空则由 daemon 自动创建');
    expect(screen.queryByRole('switch', { name: '创建后立即启动' })).toBeNull();
    rerender(
      <ShellLayoutContext.Provider value={{ compact: false, back: () => undefined, backLabel: '返回对话' }}>
        <AgentEditView model={create('Ops')} actions={actions({ onCreate })} />
      </ShellLayoutContext.Provider>,
    );
    fireEvent.click(screen.getByRole('button', { name: '创建' }));
    expect(onCreate).toHaveBeenCalledTimes(1);
  });

  it('does not render a directory value when the controller cannot confirm its visibility', () => {
    inShell(<AgentEditView model={model({ tab: 'run', cwd: '~/private', cwdVisible: false })} actions={actions()} />);
    expect(screen.queryByLabelText('工作目录')).toBeNull();
    expect(screen.queryByText('~/private')).toBeNull();
  });

  it('explains that a running Agent directory is read-only until it is stopped', () => {
    inShell(<AgentEditView model={model({
      tab: 'run', cwd: '~/running', cwdVisible: true, cwdEditable: false, runState: '运行中 · 本机',
    })} actions={actions()} />);
    expect(screen.getByText('~/running')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('工作目录只读');
    expect(screen.getByRole('status')).toHaveTextContent('请先停止 Agent 后再修改');
    expect(screen.queryByLabelText('工作目录')).toBeNull();
  });

  it('shows deliberate recovery actions after an unknown create', () => {
    const onRetryCreate = vi.fn();
    const onDiscard = vi.fn();
    const onOpenContacts = vi.fn();
    inShell(<AgentEditView model={model({
      mode: { kind: 'create' }, base: null, agentId: null, draft: emptyDraft(), publish: { state: 'unknown' },
    })} actions={actions({ onRetryCreate, onDiscard, onOpenContacts })} />);
    expect(screen.getByRole('alert').textContent).toContain('创建结果未知');
    expect(screen.getByRole('alert').textContent).toContain('重试会再次发送创建请求');
    expect(screen.queryByRole('button', { name: /^创建$/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '去通讯录查看' }));
    fireEvent.click(screen.getByRole('button', { name: '重试创建' }));
    fireEvent.click(screen.getByRole('button', { name: '放弃草稿' }));
    expect(onOpenContacts).toHaveBeenCalledTimes(1);
    expect(onRetryCreate).toHaveBeenCalledTimes(1);
    expect(onDiscard).toHaveBeenCalledTimes(1);
  });

  it('links the gateway account to the device page only when it is reachable', () => {
    const onOpenDevice = vi.fn();
    const { unmount } = inShell(<AgentEditView model={model({ tab: 'run' })} actions={actions({ onOpenDevice })} />);
    fireEvent.click(screen.getByRole('button', { name: '网关账号（所有 Agent 共用）' }));
    expect(onOpenDevice).toHaveBeenCalledTimes(1);
    unmount();
    inShell(<AgentEditView model={model({ tab: 'run' })} actions={actions()} />);
    expect(screen.queryByRole('button', { name: '网关账号（所有 Agent 共用）' })).toBeNull();
    expect(screen.getByText('网关账号（所有 Agent 共用）')).toBeInTheDocument();
  });

  it.each([
    ['loading', /正在加载/],
    ['gone', /这个 Agent 已不存在/],
  ] as const)('replaces the tabs while %s', (status, text) => {
    inShell(<AgentEditView model={model({ status })} actions={actions()} />);
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it('retries a failed read', () => {
    const onRetry = vi.fn();
    inShell(<AgentEditView model={model({ status: 'error', error: '读取 cell 失败。' })} actions={actions({ onRetry })} />);
    expect(screen.getByText('读取 cell 失败。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
