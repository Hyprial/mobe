/**
 * Issue #1502 (2026-12-20; journey #1469 E5/E5b, t1rd ruling: 重置 on every Agent): the main Agent (`main: true`) has no
 * 删除; every Agent has 重置, which lists what is cleared and kept from `agent.reset.preview` and confirms with its
 * `operationId`. Runs against the in-browser Contract Mock (`with-main-agent`, `two-harnesses-no-entry`,
 * `main-agent-no-harness`, the reset preview and `stale` examples).
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { HttpTransport } from '../../../../src/client';
import { connectContractMock, type Selection } from '../../../../src/dev/contract-mock/index';
import { AgentPanelView } from '../../../../src/features/agents/impl/panel/AgentPanelView';
import {
  useAgentPanelController,
  type AgentPanelControllerInput,
} from '../../../../src/features/agents/impl/panel/use-agent-panel-controller';
import { createAgentPorts } from '../../../../src/features/agents/impl/ports/agent-ports';

function Panel(props: AgentPanelControllerInput) {
  const { model, actions, deleteDialog, resetDialog } = useAgentPanelController(props);
  return (
    <AgentPanelView agentId={props.agentId} model={model} actions={actions} deleteDialog={deleteDialog}
      resetDialog={resetDialog} />
  );
}

async function mount(agentId: string, selection: Selection = { scenario: 'success' }) {
  const bootstrap = await connectContractMock(selection);
  const ports = createAgentPorts(bootstrap.connection).panel;
  const shell = { toast: vi.fn(), notify: vi.fn(), close: vi.fn() };
  const onOpenMembers = vi.fn();
  const view = render(
    <Panel agentId={agentId} ports={ports} shell={shell} avatar={{ look: null, image: null }} onOpenMembers={onOpenMembers} />,
  );
  await screen.findByRole('heading', { name: agentId });
  await screen.findByRole('switch', { name: '启用' });
  return { ...view, shell, onOpenMembers };
}

describe('main Agent and reset in the Agent panel', () => {
  it('offers 重置 and no 删除 for the main Agent, and asks to choose a harness', async () => {
    await mount('mobe');
    expect(await screen.findByRole('button', { name: '重置' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '删除 Agent' })).toBeNull();
    expect(await screen.findByText('给 mobe 选一个 harness')).toBeTruthy();
  });

  it('offers both 删除 and 重置 for an ordinary Agent and says why its two harnesses cannot start', async () => {
    await mount('pair');
    expect(await screen.findByRole('button', { name: '重置' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '删除 Agent' })).toBeTruthy();
    expect(await screen.findByText('有 2 个 harness，请先选默认 harness')).toBeTruthy();
    expect(screen.getByRole('switch', { name: '启用' })).toBeDisabled();
  });

  it('keeps 删除 Agent last with 重置 beside it, and 重置 no louder than 删除', async () => {
    const { container } = await mount('pair');
    await screen.findByRole('button', { name: '重置' });
    const footer = container.querySelector('.agent-panel__footer') as HTMLElement;
    const buttons = within(footer).getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual(['重置', '删除 Agent']);
    expect(buttons[0]!.className).toContain('ui-button--ghost');
    expect(buttons[1]!.className).toContain('ui-button--danger');
  });

  it('lists what reset clears and keeps, confirms with the preview operation and rereads the Agent', async () => {
    const invoke = vi.spyOn(HttpTransport.prototype, 'invoke');
    try {
      const { shell } = await mount('mobe');
      fireEvent.click(await screen.findByRole('button', { name: '重置' }));
      const dialog = await screen.findByRole('dialog', { name: '重置 mobe' });
      const clears = await within(dialog).findByRole('list', { name: '会清除' });
      for (const label of ['harness', '模型', '工作目录', '启动参数']) {
        expect(within(clears).getByText(label)).toBeTruthy();
      }
      const keeps = within(dialog).getByRole('list', { name: '会保留' });
      for (const label of ['名字', '头像', '地址', '对话历史']) {
        expect(within(keeps).getByText(label)).toBeTruthy();
      }
      expect(within(dialog).getByText(/会先停止它/)).toBeTruthy();

      const listsBefore = invoke.mock.calls.filter(([method]) => method === 'agent.list').length;
      await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '重置' })); });
      await waitFor(() => expect(shell.toast).toHaveBeenCalledWith('已重置 mobe'));
      expect(screen.queryByRole('dialog', { name: '重置 mobe' })).toBeNull();
      const reset = invoke.mock.calls.find(([method]) => method === 'agent.reset');
      expect(reset?.[1]).toEqual({ operationId: 'example-reset-operation' });
      await waitFor(() => expect(invoke.mock.calls.filter(([method]) => method === 'agent.list').length)
        .toBeGreaterThan(listsBefore));
      expect(shell.close).not.toHaveBeenCalled();
    } finally {
      invoke.mockRestore();
    }
  });

  it('previews again when the daemon answers PREVIEW_STALE and resets nothing', async () => {
    const { shell } = await mount('mobe', { scenario: 'success', cases: { 'agent.reset': 'stale' } });
    fireEvent.click(await screen.findByRole('button', { name: '重置' }));
    const dialog = await screen.findByRole('dialog', { name: '重置 mobe' });
    await within(dialog).findByRole('list', { name: '会清除' });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '重置' })); });
    await waitFor(() => expect(within(dialog).getByText(/已重新列出/)).toBeTruthy());
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('says why when the daemon refuses to delete the main Agent', async () => {
    const { connection } = await connectContractMock({ scenario: 'success', cases: { 'agent.destroy.preview': 'main-agent' } });
    const failure = await connection.client.agent.destroy.preview({ name: 'mobe' }).catch((error: unknown) => error);
    const { methodFailureMessage, DESTROY_DECLARED_ERROR_TEXT, toAgentRequestError } = await import(
      '../../../../src/features/agents/impl/api/agent-writes'
    );
    expect(methodFailureMessage(DESTROY_DECLARED_ERROR_TEXT, toAgentRequestError(failure)).text).toContain('主 Agent 不能删除');
  });
});
