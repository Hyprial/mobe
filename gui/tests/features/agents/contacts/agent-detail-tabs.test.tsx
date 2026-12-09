/**
 * implG4 (2026-11-02)：四页签 Agent 详情（概览 | 接入 | 凭据 | 关联）。
 *
 * - 头部常显：所有者 / 主机 / harness·模型 / 所属组织 / 平台绑定 / 运行状态，
 *   停止与开始对话按钮；页签切换不改数据权威。
 * - 凭据页签：只读当前 Key 授权与 Auth 不可读取事实；编辑经“编辑凭据”弹窗完成，
 *   授权记录不证明凭据可用。
 * - 页签随能力出现：平台绑定需要 adapterBindings，凭据需要 agentsApi，所属组织
 *   需要 orgSections；没有对应来源的页签不渲染，不再有禁用页签和预留卡。
 * - 概览：已移除 link.list 调用与连接记录；组织复用 dev-04
 *   AgentOrgPanel。
 * - Retired input (GUI rework F-d1, 2026-12-08): the Agent 设置 jump callback
 *   (onNavigateConnections) left with the connections page; the prop is gone from
 *   AgentDetail and CredentialsTab.
 */
import { createTestAgentsApi as createAgentsApi } from '../../../unified-backend/agents-test-client';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { AgentDetail } from '../../../../src/features/agents/impl/AgentDetail';
import { getAgentExtension } from '../../../../src/features/agents/impl/agent-extensions';
import type { AgentsApi } from '../../../../src/features/agents/impl/api';
import { MethodRefusedError } from '../../../../src/client';
import { AgentOrgPanel } from '../../../../src/features/org';

import { AGENTS_DETAIL_AVAILABLE } from '../../../fixtures/agents/agent-detail';
import { extensionWithGrantStates } from '../../../fixtures/agents/agent-detail-tabs';

// Radix Select 在 jsdom 打开弹出层需要这些 API 存在（真实浏览器原生提供）。
beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.Element.prototype.setPointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

function detailRender(overrides: {
  extension?: ReturnType<typeof extensionWithGrantStates>;
  onStartChat?: () => void;
  providerStatus?: 'ok' | 'pending' | 'error' | 'unavailable';
  withoutApi?: boolean;
  withRuntime?: boolean;
  providerGrants?: readonly {
    readonly grantId: string;
    readonly provider: string;
    readonly state: string;
    readonly keyId?: string | null;
  }[];
}) {
  const user = userEvent.setup();
  const api = createAgentsApi({
    async request(method) {
      throw new Error(`unexpected method ${method}`);
    },
  });
  api.providerStatus = async () => {
    if (overrides.providerStatus === 'pending') return new Promise(() => {});
    if (overrides.providerStatus === 'error') throw new Error('provider status failed');
    if (overrides.providerStatus === 'unavailable') throw new MethodRefusedError('agent.secret.list', 'METHOD_NOT_AVAILABLE');
    return (overrides.providerGrants ?? []).map(grant => ({
      code: null, keyId: null, owner: null, expiresAtMs: null, unsealable: false, ...grant,
    })) as Awaited<ReturnType<NonNullable<AgentsApi['providerStatus']>>>;
  };

  render(
    <AgentDetail
      agent={AGENTS_DETAIL_AVAILABLE}
      extension={
        overrides.extension ??
        extensionWithGrantStates([
          { provider: 'anthropic', state: 'ok', grantedAtLabel: '10-28 14:02' },
        ])
      }
      organizations={[]}
      onStartChat={overrides.onStartChat}
      onRuntimeAction={overrides.withRuntime
        ? async () => ({ tone: 'status', text: '已启动', dispatched: true })
        : undefined}
      agentsApi={overrides.withoutApi ? undefined : api}
    />,
  );
  return { user };
}

describe('agent detail four-tab shell (implG4)', () => {
  it('uses one lifecycle button and does not replay start while waiting for the observed state', async () => {
    const user = userEvent.setup();
    let finish!: (value: { tone: 'status'; text: string; dispatched: boolean; awaitingObservation: boolean }) => void;
    const action = vi.fn((_kind: 'start' | 'stop') => new Promise<{ tone: 'status'; text: string; dispatched: boolean; awaitingObservation: boolean }>(resolve => { finish = resolve; }));
    const refresh = vi.fn();
    const props = {
      agent: AGENTS_DETAIL_AVAILABLE, organizations: [],
      onRuntimeAction: action, onRefreshRuntime: refresh,
    };
    const view = render(<AgentDetail {...props}
      extension={extensionWithGrantStates([], { runtime: 'offline', preferredHarness: 'claude' })} />);
    expect(screen.queryByRole('button', { name: '停止' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '启动' }));
    await user.click(screen.getByRole('button', { name: '保存并启动' }));
    expect(screen.getByRole('button', { name: '启动中…' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '设置模型…' })).toBeDisabled();
    await act(async () => finish({ tone: 'status', text: '已受理', dispatched: true, awaitingObservation: true }));
    await user.click(screen.getByRole('button', { name: '刷新状态' }));
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(action).toHaveBeenCalledTimes(1);
    view.rerender(<AgentDetail {...props}
      extension={extensionWithGrantStates([], { runtime: 'online', preferredHarness: 'claude' })} />);
    expect(screen.getByRole('button', { name: '停止' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: '启动' })).toBeNull();
    expect(screen.getByRole('button', { name: '设置模型…' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: '停止' }));
    expect(screen.getByRole('button', { name: '停止中…' })).toBeDisabled();
    expect(action.mock.calls.at(-1)?.[0]).toBe('stop');
  });
  it('keeps the creation harness fixed and does not offer an Auth vendor override', async () => {
    const { user } = detailRender({ withRuntime: true,
      extension: extensionWithGrantStates([], { runtime: 'offline', preferredHarness: 'codex' }) });
    await user.click(screen.getByRole('button', { name: '设置模型…' }));
    const dialog = screen.getByRole('dialog', { name: '启动 Agent' });
    expect(within(dialog).queryByRole('combobox', { name: 'harness' })).toBeNull();
    expect(within(dialog).getByLabelText('harness')).toHaveValue('codex');
    expect(within(dialog).getByLabelText('harness')).toHaveAttribute('readonly');
    expect(within(dialog).queryByLabelText(/服务商/)).toBeNull();
    expect(within(dialog).queryByPlaceholderText('留空使用已保存配置')).toBeNull();
  });
  it('requires a model with an explicit Pi provider before dispatching start', async () => {
    const { user } = detailRender({ withRuntime: true,
      extension: extensionWithGrantStates([], { runtime: 'offline', preferredHarness: 'pi' }) });
    await user.click(screen.getByRole('button', { name: '设置模型…' }));
    const dialog = screen.getByRole('dialog', { name: '启动 Agent' });
    await user.type(within(dialog).getByLabelText(/服务商/), 'kimi-coding');
    expect(within(dialog).getByRole('button', { name: '保存并启动' })).toBeDisabled();
    await user.type(within(dialog).getByLabelText(/^模型/), 'kimi-for-coding');
    await user.clear(within(dialog).getByLabelText('工作目录'));
    await user.type(within(dialog).getByLabelText('工作目录'), '/tmp/project');
    await user.click(within(dialog).getByRole('checkbox', { name: '信任此工作目录并允许自动恢复' }));
    expect(within(dialog).getByRole('button', { name: '保存并启动' })).toBeEnabled();
  });

  it('shows the creation harness and distinguishes an unspecified model', async () => {
    const { user } = detailRender({
      withRuntime: true,
      extension: extensionWithGrantStates([], {
        runtime: 'offline',
        preferredHarness: 'claude',
      }),
    });

    const facts = document.querySelector('dl.agent-detail-facts') as HTMLElement;
    expect(facts).not.toHaveTextContent('claude（默认）');
    expect(facts).not.toHaveTextContent('（首选）');

    const more = screen.getByTestId('agent-more-info');
    expect(within(more).queryByText('运行 harness')).toBeNull();
    expect(within(more).queryByText('创建时 harness')).toBeNull();
    expect(within(more).getByTestId('overview-harness')).toHaveTextContent('claude');
    expect(within(more).getByTestId('overview-model')).toHaveTextContent('未设置');

    await user.click(within(more).getByRole('button', { name: '设置模型…' }));
    expect(screen.getByRole('dialog', { name: '启动 Agent' })).toBeInTheDocument();
  });


  it('G4-1: the 组织 card never renders blank — explicit state line when the org source is absent', async () => {
    const user = userEvent.setup();
    render(
      <AgentDetail
        agent={AGENTS_DETAIL_AVAILABLE}
        extension={extensionWithGrantStates([])}
        organizations={[]}
        orgSections={
          <AgentOrgPanel
            agentId={AGENTS_DETAIL_AVAILABLE.id}
            agentName={AGENTS_DETAIL_AVAILABLE.displayName}
            dispatch={vi.fn()}
          />
        }
      />,
    );
    const detail = screen.getByTestId('agent-detail-panel');

    await user.click(within(detail).getByRole('tab', { name: '所属组织' }));

    const org = within(detail).getByTestId('relations-org');
    expect(org).toHaveAttribute('data-org-state', 'unknown');
    expect(within(org).getByText('组织状态未确认。')).toBeInTheDocument();
  });
});

describe('credential chips and notices (component level)', () => {
  it('renders every Key grant state chip without claiming availability', async () => {
    const { user } = detailRender({
      providerGrants: [
        { grantId: 'anthropic', provider: 'anthropic', state: 'ok' },
        { grantId: 'openai', provider: 'openai', state: 'recipient-pending' },
        { grantId: 'deepseek', provider: 'deepseek', state: 'unseal-failed' },
        { grantId: 'zhipu', provider: 'zhipu', state: 'missing' },
        { grantId: 'codex', provider: 'codex', state: 'revoked' },
        { grantId: 'pi', provider: 'pi', state: 'unavailable' },
      ],
    });
    await user.click(screen.getByRole('tab', { name: '凭据' }));
    const rows = await screen.findByTestId('agent-key-grants');
    for (const label of ['已授权', '等待原主人设备', '解封失败', '未授权', '已撤销', '状态不可用']) {
      expect(within(rows).getByText(label)).toBeInTheDocument();
    }
    expect(within(rows).queryByText('已连接')).not.toBeInTheDocument();
    expect(within(rows).queryByText('可用')).not.toBeInTheDocument();
  });

  it('aggregates abnormal credential states into 需要注意 with a jump link', async () => {
    const { user } = detailRender({
      providerGrants: [
        { grantId: 'openai', provider: 'openai', state: 'recipient-pending' },
        { grantId: 'deepseek', provider: 'deepseek', state: 'unseal-failed' },
      ],
    });

    const notices = await screen.findByTestId('overview-notices');
    expect(await within(notices).findByText(/等待原主人设备/)).toBeInTheDocument();
    expect(within(notices).getByText(/解封失败/)).toBeInTheDocument();

    await user.click(
      within(notices).getAllByRole('button', { name: /去凭据/ })[0],
    );
    expect(
      screen.getByRole('tab', { name: '凭据' }),
    ).toHaveAttribute('aria-selected', 'true');
  });

  it.each(['pending', 'error', 'unavailable'] as const)('keeps %s Key reads out of unrelated overview health', async (providerStatus) => {
    detailRender({ providerStatus });
    await screen.findByTestId('overview-activity');
    expect(screen.queryByTestId('overview-notices')).toBeNull();
    expect(document.body.textContent).not.toMatch(/暂无异常/);
  });

  it('does not turn an observed Secret grant into an abnormal credential', async () => {
    detailRender({ providerGrants: [{ grantId: 'model-deepseek', provider: 'deepseek', state: 'granted' }] });
    await screen.findByTestId('overview-notices');
    expect(screen.queryByText('凭据授权状态异常')).toBeNull();
    expect(screen.queryByText('已连接')).toBeNull();
  });

  it('scopes the empty notice to the loaded facts', async () => {
    detailRender({});
    expect((await screen.findByTestId('overview-notices')).textContent).toContain(
      '已读取信息中暂无异常。',
    );
  });

  it('renders no 编辑凭据 control without a credential write source', async () => {
    const { user } = detailRender({ providerGrants: [] });
    await user.click(screen.getByRole('tab', { name: '凭据' }));
    expect(screen.queryByText('暂无 Auth 状态查询。')).toBeNull();
    expect(screen.queryByRole('button', { name: '编辑凭据' })).toBeNull();
    expect(document.body.textContent).not.toMatch(/不可用|暂不/);
  });

  it('keeps G1-1: grant inventory never claims a usable credential', () => {
    detailRender({
      extension: extensionWithGrantStates([
        { provider: 'anthropic', state: 'ok', grantedAtLabel: '10-28 14:02' },
      ]),
    });
    expect(screen.queryByText('已连接')).not.toBeInTheDocument();
    expect(screen.queryByText('可用')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '开始对话' })).toBeNull();
  });
});

describe('header stop wiring (migrated from the manage panel)', () => {
  it('renders no stop button when no runtime handler is wired', () => {
    detailRender({});
    expect(screen.queryByRole('button', { name: '停止' })).toBeNull();
  });
});

describe('v13 · hierarchy header and link labelling', () => {
  it('hides the runtime-environment row when both values are empty', () => {
    render(
      <AgentDetail
        agent={{
          id: 'worker', displayName: 'Worker', role: '测试', avatarTone: 'grey',
          modelLabel: '未指定模型', capabilities: [], organizationLabel: '组织状态未确认',
          ownerLabel: '我', host: '本机', availability: 'unknown',
          model: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
          channel: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
        } as never}
        extension={getAgentExtension(undefined, 'worker')}
        organizations={[]}
      />,
    );
    const facts = document.querySelector('dl.agent-detail-facts') as HTMLElement;
    expect(within(facts).queryByTestId('agent-detail-harness-model')).toBeNull();
  });

  it('shows only the harness value when the model is absent', () => {
    const extension = getAgentExtension({ worker: { harness: 'claude' } }, 'worker');
    expect(extension.harness).toBe('claude');
    expect(extension.model).toBeUndefined();

    render(
      <AgentDetail
        agent={{
          id: 'worker', displayName: 'Worker', role: '测试', avatarTone: 'grey',
          modelLabel: '未指定模型', capabilities: [], organizationLabel: '组织状态未确认',
          ownerLabel: '我', host: '本机', availability: 'unknown',
          model: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
          channel: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
        } as never}
        extension={extension}
        organizations={[]}
      />,
    );
    const row = screen.getByTestId('overview-harness');
    expect(row.textContent).toBe('claude');
    expect(row.textContent).not.toContain('·');
  });

  it('shows only the model value when the harness is absent', () => {
    const extension = getAgentExtension({ worker: { model: 'claude-sonnet-4.6' } }, 'worker');
    expect(extension.harness).toBeUndefined();
    expect(extension.preferredHarness).toBeUndefined();
    expect(extension.model).toBe('claude-sonnet-4.6');

    render(
      <AgentDetail
        agent={{
          id: 'worker', displayName: 'Worker', role: '测试', avatarTone: 'grey',
          modelLabel: '未指定模型', capabilities: [], organizationLabel: '组织状态未确认',
          ownerLabel: '我', host: '本机', availability: 'unknown',
          model: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
          channel: { kind: 'unknown', label: '状态未确认', sourceLabel: '状态未确认' },
        } as never}
        extension={extension}
        organizations={[]}
      />,
    );
    const row = screen.getByTestId('overview-model');
    expect(row.textContent).toBe('claude-sonnet-4.6');
    expect(row.textContent).not.toContain('·');
  });
});

describe('start-chat availability follows the navigation callback', () => {
  const baseAgent = {
    id: 'worker', displayName: 'Worker', role: '测试', avatarTone: 'grey' as const,
    modelServiceId: null, channelServiceId: null, organizationId: null,
    modelLabel: '未指定模型', capabilities: [], organizationLabel: '组织状态未确认',
    ownerLabel: '我', host: '本机', availability: 'unknown' as const,
    model: { kind: 'unknown' as const, label: '状态未确认', sourceLabel: '状态未确认' },
    channel: { kind: 'unknown' as const, label: '状态未确认', sourceLabel: '状态未确认' },
  };

  it('enables 开始对话 when the caller provides the navigation callback', () => {
    render(
      <AgentDetail
        agent={baseAgent}
        extension={getAgentExtension(undefined, 'worker')}
        organizations={[]}
        onStartChat={() => {}}
      />,
    );
    expect(screen.getByRole('button', { name: '开始对话' })).toBeEnabled();
  });

  it('renders no 开始对话 without a target callback', () => {
    render(
      <AgentDetail
        agent={baseAgent}
        extension={getAgentExtension(undefined, 'worker')}
        organizations={[]}
      />,
    );
    expect(screen.queryByRole('button', { name: '开始对话' })).toBeNull();
  });
});


it('unlocks configuration when readback settles an unknown startup and retains the refusal on remount', async () => {
  const user = userEvent.setup();
  const action = vi.fn(async () => ({ tone: 'error' as const, text: '结果未知', dispatched: true, awaitingObservation: true }));
  const props = { agent: AGENTS_DETAIL_AVAILABLE, organizations: [],
    onSave: async () => ({ kind: 'failed' as const, message: 'unused' }),
    onDelete: async () => ({ kind: 'failed' as const, message: 'unused' }),
    onRuntimeAction: action, onRefreshRuntime: vi.fn(),
    extension: extensionWithGrantStates([], { runtime: 'unknown', preferredHarness: 'claude' }),
  };
  const view = render(<AgentDetail {...props} />);
  await user.click(screen.getByRole('button', { name: '启动' }));
  await user.click(screen.getByRole('button', { name: '保存并启动' }));
  expect(await screen.findByRole('button', { name: '刷新状态' })).toBeVisible();
  const row = { actor: AGENTS_DETAIL_AVAILABLE.id, uri: AGENTS_DETAIL_AVAILABLE.id,
    startupFailure: { operationId: 'failed-start', message: '启动失败：未找到所选模型，请修改模型配置后重新启动。' } } as never;
  view.rerender(<AgentDetail {...props} directoryRows={[row]} />);
  expect(screen.getByRole('button', { name: '启动' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '设置模型…' })).toBeEnabled();
  expect(screen.queryByText('已读取信息中暂无异常。')).toBeNull();
  expect(screen.getByRole('alert')).toHaveTextContent('未找到所选模型');
  view.unmount();
  render(<AgentDetail {...props} directoryRows={[row]} />);
  expect(screen.getByRole('alert')).toHaveTextContent('未找到所选模型');
  expect(action).toHaveBeenCalledTimes(1);
});
