/**
 * Issue #1502 (2026-12-20; journey #1469 E5/E5b, t1rd ruling: 重置 on every Agent): the main Agent (`main: true`) has no
 * 删除; every Agent has 重置, which lists what is cleared and kept from `agent.reset.preview` and confirms with its
 * `operationId`. Runs against the in-browser Contract Mock (`with-main-agent`, `two-harnesses-no-entry`,
 * `main-agent-no-harness`, the reset preview and `stale` examples).
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { DomainError, HttpTransport } from '../../../../src/client';
import { connectContractMock, type Selection } from '../../../../src/dev/contract-mock/index';
import type { AgentResetPreviewResult } from '../../../../src/client/generated/types';
import { AgentPanelView } from '../../../../src/features/agents/impl/panel/AgentPanelView';
import { ResetAgentDialog } from '../../../../src/features/agents/impl/panel/reset/ResetAgentDialog';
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

function preview(overrides: Partial<AgentResetPreviewResult> = {}): AgentResetPreviewResult {
  return {
    ok: true, actor: 'agent:acme:node-1:worker', agent: 'worker', operationId: 'op-1', expiresAt: Number.MAX_SAFE_INTEGER,
    clears: ['harness', 'modelBindings', 'cwd', 'launchSpecs', 'harnessArgs', 'preferredHarness', 'provider', 'model',
      'lastHarness', 'lastSessionId', 'runtimeCapabilities'],
    removedMembers: [],
    keeps: ['address', 'displayName', 'avatar', 'memory', 'conversations', 'groups'],
    main: false, running: true, summary: 'Reset.', ...overrides,
  } as AgentResetPreviewResult;
}

function dialog(running: boolean | null, result: AgentResetPreviewResult) {
  render(<ResetAgentDialog name="worker" running={running} load={async () => result} confirm={vi.fn()} onReset={vi.fn()}
    onCancel={vi.fn()} />);
  return screen.findByRole('dialog', { name: '重置 worker' });
}

describe('reset confirmation wording', () => {
  it('groups the cleared fields into four plain items and never shows a field name', async () => {
    const box = await dialog(true, preview());
    const clears = await within(box).findByRole('list', { name: '会清除' });
    expect(within(clears).getAllByRole('listitem').map((item) => item.textContent))
      .toEqual(['harness', '模型', '工作目录', '启动参数']);
    expect(box.textContent).not.toMatch(/lastSessionId|runtimeCapabilities|modelBindings|launchSpecs|preferredHarness/);
    expect(within(box).queryByText('主 Agent 标记')).toBeNull();
    expect(box.textContent).not.toMatch(/工具权限规则|附加 harness 成员/);
  });

  it('puts custom tool rules first as the daemon lists them, says the defaults apply, and names extra members', async () => {
    const box = await dialog(true, preview({
      clears: ['customDeny', 'customAllow', 'harness', 'model'], removedMembers: ['worker-codex', 'worker-pi'],
    }));
    const clears = await within(box).findByRole('list', { name: '会清除' });
    expect(within(clears).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      '自定义工具权限规则（禁止）', '自定义工具权限规则（允许）', 'harness', '模型', '附加 harness 成员：worker-codex、worker-pi',
    ]);
    expect(within(box).getByText('重新选 harness 后使用默认的工具权限规则，自定义规则需要重新设置。')).toBeTruthy();
  });

  it.each([
    [['customDeny', 'customAllow'], '重置后主 Agent 没有任何禁止规则，自定义规则需要重新设置。'],
    [['customAllow'], '重新选 harness 后，自定义规则需要重新设置。'],
  ] as const)('does not promise default rules to the main Agent: %j', async (custom, note) => {
    const box = await dialog(false, preview({ main: true, running: false, clears: [...custom, 'harness'] }));
    expect(await within(box).findByText(note)).toBeTruthy();
    expect(box.textContent).not.toContain('默认的工具权限规则');
  });

  it('says the Agent is stopped first only when it is confirmed running', async () => {
    const box = await dialog(true, preview());
    await within(box).findByRole('list', { name: '会清除' });
    expect(within(box).getByText('它正在运行，重置会先停止它。')).toBeTruthy();
  });

  it('says nothing about stopping for a confirmed stopped Agent the preview also reports stopped', async () => {
    const box = await dialog(false, preview({ running: false }));
    await within(box).findByRole('list', { name: '会清除' });
    expect(within(box).queryByText(/停止它/)).toBeNull();
  });
});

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
      expect(within(clears).getAllByRole('listitem').map((item) => item.textContent))
        .toEqual(['自定义工具权限规则（禁止）', '自定义工具权限规则（允许）', 'harness', '模型', '工作目录', '启动参数',
          '附加 harness 成员：mobe-codex']);
      const keeps = within(dialog).getByRole('list', { name: '会保留' });
      expect(within(keeps).getAllByRole('listitem').map((item) => item.textContent))
        .toEqual(['名字', '头像', '地址', '记忆', '对话历史', '所在的群', '平台接入', '主 Agent 标记']);
      expect(within(dialog).getByText('如果它正在运行，重置会先停止它。')).toBeTruthy();
      expect(within(dialog).queryByText('它正在运行，重置会先停止它。')).toBeNull();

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

  it('warns the Agent may have stopped and previews again when the daemon answers PREVIEW_STALE', async () => {
    const { shell } = await mount('mobe', { scenario: 'success', cases: { 'agent.reset': 'stale' } });
    fireEvent.click(await screen.findByRole('button', { name: '重置' }));
    const dialog = await screen.findByRole('dialog', { name: '重置 mobe' });
    await within(dialog).findByRole('list', { name: '会清除' });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '重置' })); });
    await within(dialog).findByText(
      'Agent 已发生变化，重置没有完成，它可能已经停止运行。已重新列出会清除和保留的内容，请再确认一次。',
    );
    expect(within(dialog).getByRole('list', { name: '会清除' })).toBeTruthy();
    expect(shell.toast).not.toHaveBeenCalled();
  });

  it('keeps the PREVIEW_STALE warning when the replacement preview fails to load', async () => {
    const load = vi.fn<() => Promise<AgentResetPreviewResult>>()
      .mockResolvedValueOnce(preview())
      .mockRejectedValueOnce(new Error('replacement preview unavailable'));
    const confirm = vi.fn().mockRejectedValueOnce(new DomainError('PREVIEW_STALE', 'changed', undefined, {
      method: 'agent.reset', requestId: null, status: 409, catalogDigest: null, dispatch: 'dispatched',
      attempts: 1, startedAt: 0, durationMs: 0,
    }));
    const onReset = vi.fn();
    render(<ResetAgentDialog name="worker" running={true} load={load} confirm={confirm} onReset={onReset}
      onCancel={vi.fn()} />);
    const box = within(await screen.findByRole('dialog', { name: '重置 worker' }));
    await box.findByRole('list', { name: '会清除' });
    fireEvent.click(box.getByRole('button', { name: '重置' }));
    await box.findByRole('alert');
    expect(box.getByText('Agent 已发生变化，重置没有完成，它可能已经停止运行。')).toBeTruthy();
    expect(box.queryByText(/已重新列出/)).toBeNull();
    expect(box.queryByRole('list', { name: '会清除' })).toBeNull();
    await waitFor(() => expect(box.getByRole('button', { name: '重新预览' })).toBeEnabled());
    expect(confirm).toHaveBeenCalledExactlyOnceWith('op-1');
    expect(onReset).not.toHaveBeenCalled();
  });

  it('does not say the Agent is running when the preview after PREVIEW_STALE reports it stopped', async () => {
    const load = vi.fn<() => Promise<AgentResetPreviewResult>>()
      .mockResolvedValueOnce(preview())
      .mockResolvedValueOnce(preview({ running: false, operationId: 'op-2' }));
    const confirm = vi.fn().mockRejectedValueOnce(new DomainError('PREVIEW_STALE', 'changed', undefined, {
      method: 'agent.reset', requestId: null, status: 409, catalogDigest: null, dispatch: 'dispatched',
      attempts: 1, startedAt: 0, durationMs: 0,
    }));
    render(<ResetAgentDialog name="worker" running={true} load={load} confirm={confirm} onReset={vi.fn()}
      onCancel={vi.fn()} />);
    const box = within(await screen.findByRole('dialog', { name: '重置 worker' }));
    await box.findByRole('list', { name: '会清除' });
    expect(box.getByText('它正在运行，重置会先停止它。')).toBeTruthy();
    fireEvent.click(box.getByRole('button', { name: '重置' }));
    await box.findByText(/它可能已经停止运行。已重新列出/);
    expect(box.queryByText('它正在运行，重置会先停止它。')).toBeNull();
    expect(box.getByText('如果它正在运行，重置会先停止它。')).toBeTruthy();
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
