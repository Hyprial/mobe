/**
 * Issue #1502 (2026-12-20; journey #1469 E4/E5): the Agent panel's own actions sit next to its identity, 编辑资料 is the
 * one place that changes the name and profile, and a switch that cannot be turned on says why in place, with a way to
 * the setting that fixes it. Fake ports cover the cell shapes the Contract Mock examples cannot select.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { DomainError } from '../../../../src/client';
import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import { createRuntimeActionHandler, type RuntimeActionHandler } from '../../../../src/features/agents/impl/api/contract-gateway';
import type { AgentModelStatus } from '../../../../src/features/agents/impl/api/model-binding';
import { AgentPanelView } from '../../../../src/features/agents/impl/panel/AgentPanelView';
import {
  useAgentPanelController,
  type AgentPanelControllerInput,
  type AgentPanelPorts,
} from '../../../../src/features/agents/impl/panel/use-agent-panel-controller';
import { createTestAgentsApi } from '../../../unified-backend/agents-test-client';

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

  const WAITING = '正在下载依赖 claude-agent-sdk，完成后自动启动';

  it('shows an Agent that waits for its download as switched on, and a click stops it (#2237)', async () => {
    const runtime = vi.fn<RuntimeActionHandler>(async () => ({ tone: 'status', text: '停止已完成，已移除 1 个运行项。', dispatched: true }));
    const waiting: AgentDirectoryRow = { ...row('offline'), runState: { runtime: 'unknown', runtimeDetail: WAITING, starting: true } };
    const list = vi.fn(async () => [waiting]);
    const { shell } = mount({ list, runtime, cellGet: async () => cell(['lead', 'review']) });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await screen.findByText(WAITING);
    expect(toggle).toBeChecked();
    expect(toggle).not.toBeDisabled();
    expect(screen.queryByText(/请先选默认 harness/)).toBeNull();

    list.mockResolvedValue([row('offline')]);
    await act(async () => { fireEvent.click(toggle); });
    expect(runtime).toHaveBeenCalledExactlyOnceWith('stop', 'worker');
    expect(shell.notify).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole('switch', { name: '启用' })).not.toBeChecked());
  });

  it.each([
    ['goes on', '正在下载依赖 claude-agent-sdk，下载在后台继续，完成后请再次启动', false],
    ['has failed', '下载依赖 claude-agent-sdk 失败，请手动启动：没有权限', true],
  ])('answers a start whose download %s with an error only when it is one (#2237)', async (_, message, isError) => {
    const api = createTestAgentsApi({ async request() {
      throw new DomainError('HARNESS_START_FAILED', message, { lastError: message }, {
        method: 'agent.start', requestId: 'r', status: 200, catalogDigest: null, attempts: 1, startedAt: 0,
        durationMs: 1, dispatch: 'dispatched',
      });
    } });
    const { shell } = mount({
      list: async () => [{ ...row('offline'), preferredHarness: 'claude' }], runtime: createRuntimeActionHandler(api)!,
      cellGet: async () => cell(['lead'], 'lead'),
      readMember: async () => ({
        member: 'lead', agentId: 'a.worker', cell: { revision: 3, intentMatches: true }, binding: null,
        operation: null, cleanupPending: false,
      } as unknown as AgentModelStatus),
    });
    const toggle = await screen.findByRole('switch', { name: '启用' });
    await waitFor(() => expect(toggle).not.toBeDisabled());
    await act(async () => { fireEvent.click(toggle); });
    if (isError) {
      expect(shell.notify).toHaveBeenCalledExactlyOnceWith({ tone: 'error', text: `${message}。` });
      expect(shell.toast).not.toHaveBeenCalled();
    } else {
      expect(shell.toast).toHaveBeenCalledExactlyOnceWith(`${message}。`);
      expect(shell.notify).not.toHaveBeenCalled();
    }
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
