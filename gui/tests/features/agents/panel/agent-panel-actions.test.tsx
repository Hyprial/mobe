/**
 * Issue #1502 (2026-12-20; journey #1469 E4/E5): the Agent panel's own actions sit next to its identity, 编辑资料 is the
 * one place that changes the name and profile, and a switch that cannot be turned on says why in place, with a way to
 * the setting that fixes it. Fake ports cover the cell shapes the Contract Mock examples cannot select.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import type { RuntimeActionHandler, RuntimeActionOutcome } from '../../../../src/features/agents/impl/api/contract-gateway';
import { AgentPanelView } from '../../../../src/features/agents/impl/panel/AgentPanelView';
import {
  useAgentPanelController,
  type AgentPanelControllerInput,
  type AgentPanelPorts,
} from '../../../../src/features/agents/impl/panel/use-agent-panel-controller';

function Panel(props: AgentPanelControllerInput) {
  const { model, actions, deleteDialog } = useAgentPanelController(props);
  return <AgentPanelView agentId={props.agentId} model={model} actions={actions} deleteDialog={deleteDialog} />;
}

function mount(ports: AgentPanelPorts, extra: Partial<AgentPanelControllerInput> = {}) {
  const shell = { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
  const view = render(<Panel agentId="worker" ports={ports} shell={shell} avatar={{ look: null, image: null }} {...extra} />);
  return { ...view, shell };
}

function row(runtime: 'online' | 'offline'): AgentDirectoryRow {
  return {
    actor: 'worker', agentId: 'a.worker', uri: 'agent:acme:node-1:worker', displayName: 'Worker', owner: 'acme',
    host: 'node-1', provider: null, model: null, harness: 'claude', preferredHarness: null, capabilities: [],
    runState: { runtime }, cwd: '/work/worker', homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

function cell(harness: readonly string[], entry: string | null = null): AgentCellGetResult {
  return {
    ok: true,
    cell: {
      cellId: 'c.1',
      revision: 3,
      members: harness.map((ref) => ({ ref, role: 'harness' })),
      params: {
        'cell.members': Object.fromEntries(harness.map((ref) => [ref, { kind: 'claude' }])),
        ...(entry ? { 'cell.entry': entry } : {}),
      },
    },
    snapshot: null,
  } as AgentCellGetResult;
}

const NOT_WOKEN = 'This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: '
  + 'type in the terminal. To receive messages automatically, run it in the background.';
const notWokenNotice = (name: string) => ({
  tone: 'warning', text: name + ' 在终端里用 Magpie 模型，新消息不会自动叫醒它，需要在终端里输入；要自动收消息，请用后台方式。',
});

const head = (container: HTMLElement) => container.querySelector('.agent-panel__head') as HTMLElement;
const bar = (container: HTMLElement) => container.querySelector('.ui-object-panel__bar') as HTMLElement;

describe('Agent panel actions next to the identity', () => {
  it('puts 编辑资料 beside the name and status, not in the corner bar, and drops the separate 重命名', async () => {
    const onEdit = vi.fn();
    const { container } = mount({ list: async () => [row('offline')], rename: vi.fn() }, { onEdit });
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Worker' })).toBeTruthy());

    const edit = within(head(container)).getByRole('button', { name: '编辑资料' });
    expect(within(bar(container)).queryByRole('button', { name: /编辑/ })).toBeNull();
    expect(screen.queryByRole('button', { name: '重命名' })).toBeNull();
    fireEvent.click(edit);
    expect(onEdit).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens the name dialog from 编辑资料 when the edit page is not available', async () => {
    const { container } = mount({ list: async () => [row('offline')], rename: vi.fn() });
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Worker' })).toBeTruthy());

    fireEvent.click(within(head(container)).getByRole('button', { name: '编辑资料' }));
    expect(await screen.findByRole('dialog', { name: '编辑资料 Worker' })).toBeTruthy();
  });
});

describe('Agent panel settings rows (t1rd review of #1532)', () => {
  const longPath = '/private/var/folders/xy/0123456789abcdef/T/hg-AbCdEf/home/agents/duo/workspace';

  it('labels the harness count 「harness」, not 「成员」', async () => {
    const { container } = mount({ list: async () => [row('offline')], cellGet: async () => cell(['lead', 'review'], 'lead') });
    await screen.findByText('2 个 harness');
    const labels = [...container.querySelectorAll('.agent-panel__facts dt')].map((node) => node.textContent);
    expect(labels).toContain('harness');
    expect(labels).not.toContain('成员');
  });

  it('shows the working directory on one line with a middle ellipsis, the full path on hover, and copies it', async () => {
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    const long = { ...row('offline'), cwd: longPath };
    const { container, shell } = mount({ list: async () => [long] });
    await screen.findByRole('heading', { name: 'Worker' });

    const value = container.querySelector('.agent-panel__path') as HTMLElement;
    expect(value.getAttribute('title')).toBe(longPath);
    expect(value.querySelector('.agent-panel__path-head')?.textContent).toBe('/private/var/folders/xy/0123456789abcdef/T/hg-AbCdEf/home/agents');
    expect(value.querySelector('.agent-panel__path-tail')?.textContent).toBe('/duo/workspace');

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '复制工作目录' })); });
    expect(writeText).toHaveBeenCalledWith(longPath);
    expect(shell.toast).toHaveBeenCalledWith('已复制工作目录');
  });
});

describe('Agent panel 启用 reason in place', () => {
  it('says why a two-harness Agent without an entry cannot start, links to the setting and sends nothing', async () => {
    const runtime = vi.fn<RuntimeActionHandler>();
    const onOpenMembers = vi.fn();
    const { shell } = mount(
      { list: async () => [row('offline')], runtime, cellGet: async () => cell(['lead', 'review']) },
      { onOpenMembers },
    );

    const reason = await screen.findByText('有 2 个 harness，请先选默认 harness');
    const toggle = screen.getByRole('switch', { name: '启用' });
    expect(toggle).toBeDisabled();
    fireEvent.click(within(reason.closest('.agent-panel__reason') as HTMLElement).getByRole('button', { name: '去设置' }));
    expect(onOpenMembers).toHaveBeenCalledTimes(1);
    expect(runtime).not.toHaveBeenCalled();
    expect(shell.notify).not.toHaveBeenCalled();
  });

  it('keeps the switch usable for a running Agent so it can still be stopped', async () => {
    const runtime = vi.fn<RuntimeActionHandler>();
    mount({ list: async () => [row('online')], runtime, cellGet: async () => cell(['lead', 'review']) });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    expect(toggle).not.toBeDisabled();
    expect(screen.queryByText(/请先选默认 harness/)).toBeNull();
  });

  it('shows a reason found while starting under the switch instead of a toast', async () => {
    const runtime = vi.fn<RuntimeActionHandler>();
    const { shell } = mount({ list: async () => [row('offline')], runtime, cellGet: async () => cell(['lead']) });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    expect(toggle).not.toBeDisabled();

    await act(async () => { fireEvent.click(toggle); });
    await waitFor(() => expect(screen.getByText(/刷新/)).toBeTruthy());
    expect(screen.getByText(/刷新/).closest('.agent-panel__reason')).not.toBeNull();
    expect(shell.notify).not.toHaveBeenCalled();
    expect(runtime).not.toHaveBeenCalled();
  });
});

describe('Agent panel start warnings (#2874)', () => {
  const start = async (warnings?: readonly string[]) => {
    const runtime = vi.fn<RuntimeActionHandler>(async () => ({
      tone: 'status', text: '启动已受理，运行中。', dispatched: true, ...(warnings ? { warnings } : {}),
    }));
    const { shell } = mount({
      list: async () => [row('offline')], runtime, cellGet: async () => cell(['lead']),
      readMember: async () => ({
        agentId: 'a.worker', member: 'lead', binding: null, operation: null, cleanupPending: false,
        cell: { revision: 3, intentMatches: null },
      }),
    });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await act(async () => { fireEvent.click(toggle); });
    await waitFor(() => expect(shell.toast).toHaveBeenCalledExactlyOnceWith('启动已受理，运行中。'));
    return shell;
  };

  it('says once that new messages do not wake the Agent, next to the usual result', async () => {
    const shell = await start(['other warning', NOT_WOKEN]);
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith(notWokenNotice('Worker'));
  });

  it('names the Agent that was started when the panel shows another one before the answer', async () => {
    let finish: (outcome: RuntimeActionOutcome) => void = () => {};
    const runtime = vi.fn(() => new Promise<RuntimeActionOutcome>((resolve) => { finish = resolve; }));
    const other = { ...row('offline'), actor: 'other', agentId: 'a.other', uri: 'agent:acme:node-1:other', displayName: 'Other' };
    const ports: AgentPanelPorts = {
      list: async () => [row('offline'), other], runtime, cellGet: async () => cell(['lead']),
      readMember: async () => ({
        agentId: 'a.worker', member: 'lead', binding: null, operation: null, cleanupPending: false,
        cell: { revision: 3, intentMatches: null },
      }),
    };
    const { shell, rerender } = mount(ports, { sessionIdentity: 'user-a' });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await act(async () => { fireEvent.click(toggle); });
    expect(runtime).toHaveBeenCalledTimes(1);
    rerender(<Panel agentId="other" ports={ports} shell={shell} avatar={{ look: null, image: null }} sessionIdentity="user-a" />);
    await screen.findByRole('heading', { name: 'Other' });
    await act(async () => { finish({ tone: 'status', text: '启动已受理。', dispatched: true, warnings: [NOT_WOKEN] }); });
    expect(shell.notify).toHaveBeenCalledExactlyOnceWith({ ...notWokenNotice('Worker'), identity: 'user-a' });
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it.each([[undefined], [[]], [['other warning']]])('shows only the usual result for %o', async (warnings) => {
    const shell = await start(warnings);
    expect(shell.notify).not.toHaveBeenCalled();
  });
});
