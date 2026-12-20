/**
 * Issue #1502 (2026-12-20; journey #1469 E4/E5): the Agent panel's own actions sit next to its identity, 编辑资料 is the
 * one place that changes the name and profile, and a switch that cannot be turned on says why in place, with a way to
 * the setting that fixes it. Fake ports cover the cell shapes the Contract Mock examples cannot select.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AgentCellGetResult } from '../../../../src/client/generated/types';
import type { AgentDirectoryRow } from '../../../../src/features/agents/impl/api';
import type { RuntimeActionHandler } from '../../../../src/features/agents/impl/api/contract-gateway';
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
