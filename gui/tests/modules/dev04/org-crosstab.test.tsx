/*
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3, owner #19-#23):
 * the organisation page has no settings, invitation lists or migration tickets,
 * so the badge and in-page migration cases left with the old page. The chat
 * refusal entries now land on the new page by route.
 */
import { explicitAgentFixtureSeed } from '../../unified-backend/agents-test-client';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer } from 'react';
import { App } from '../../../src/App';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider } from '../../../src/app/capabilities';
import { createRouteRegistry, ROUTE_REGISTRY } from '../../../src/app/routes';
import { createLocalAgentGateway } from '../../../src/features/agents';
import { ChatRefusalHint, OrgDomainProvider } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { openRail, renderOrgScenario, stubRadixPointerApis } from './org-render';
import { DEMO_BASELINE, AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
import { expectUnavailableToast } from '../../support/notify-harness';
import { buildOrgDevPreview } from '../../support/org-scenarios';

beforeAll(stubRadixPointerApis);

function card(agentId: string): HTMLElement {
  return screen.getByTestId(`contact-${agentId}`);
}

describe('Agent 页的组织入口', () => {
  it('没有组织数据源时 Agent 页没有组织筛选，创建表单也不提供组织选项', async () => {
    const user = userEvent.setup();
    const seed = explicitAgentFixtureSeed();
    render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} baseline={DEMO_BASELINE} agentSeed={seed}
      agentGateway={createLocalAgentGateway({ agents: [], connections: seed.connections, organizations: [] })} />);
    await openRail(user, 'Agent');
    expect(screen.queryByLabelText('组织')).not.toBeInTheDocument();
    await user.click(screen.getAllByRole('button', { name: '创建 Agent' })[0]);
    expect(screen.queryByLabelText('所属组织')).not.toBeInTheDocument();
  });

  it('卡片显示所属组织；按组织筛选时命中的组织排第一，清除筛选一并清除', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, 'Agent');
    const writer = card('agent-writer');
    expect(writer).toHaveTextContent('mobe-dev');
    expect(writer).toHaveTextContent('acme-lab');
    expect(writer).not.toHaveTextContent('我的组织（个人）');

    await user.click(screen.getByLabelText('组织'));
    await user.click(screen.getByRole('option', { name: 'acme-lab' }));
    expect(screen.getByText('找到 2 个，共 6 个')).toBeInTheDocument();
    expect(screen.queryByTestId('contact-agent-researcher')).not.toBeInTheDocument();
    const badges = Array.from(card('agent-writer').querySelectorAll('.badge'));
    const names = badges.map((badge) => badge.textContent);
    expect(names.indexOf('acme-lab')).toBeLessThan(names.indexOf('mobe-dev'));
    expect(badges[names.indexOf('acme-lab')]).toHaveClass('badge-positive');

    await user.click(screen.getByRole('button', { name: '清除筛选' }));
    expect(screen.queryByText(/找到 \d+ 个，共 \d+ 个/)).toBeNull();
    expect(screen.getByLabelText('组织')).toHaveTextContent('全部');
  });

  it('组织概览不重复提供创建 Agent 操作', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, '组织');
    await screen.findByRole('tablist', { name: '组织页签' });
    expect(screen.queryByRole('button', { name: '在此组织新建 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '创建 Agent' })).toBeNull();
  });

  it('新建的 Agent 不会自动获得组织归属标签', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, 'Agent');
    await user.click(screen.getAllByRole('button', { name: '创建 Agent' })[0]);
    await user.type(screen.getByLabelText(/Agent 名称|名称/), '周报助手');
    await user.type(screen.getByLabelText(/职责/), '整理周报');
    await user.click(screen.getByRole('button', { name: /^创建/ }));
    await screen.findByTestId('agent-detail-panel');
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    expect(screen.getByText('未关联组织。')).toBeInTheDocument();
    await user.click(screen.getByRole('link', { name: 'Agent' }));
    const created = screen.getByText('周报助手').closest('button');
    expect(created).toHaveTextContent('未关联组织');
  });

  it('详情：所属组织一行列出全部组织；允许移出最后一个组织；加入工作组织时由操作结果通知', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, 'Agent');
    await user.click(screen.getByLabelText('组织'));
    await user.click(screen.getByRole('option', { name: '全部' }));
    await user.click(card('agent-ops'));
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    expect(within(screen.getByRole('list', { name: '所属组织列表' })).getByText('mobe-dev')).toBeInTheDocument();
    const orgs = screen.getByRole('list', { name: '所属组织列表' });
    expect(within(orgs).getByRole('button', { name: '移出' })).toBeEnabled();
    expect(screen.queryByText('每个 Agent 至少属于一个组织。')).not.toBeInTheDocument();
    await user.click(within(orgs).getByRole('button', { name: '移出' }));
    const leave = screen.getByRole('dialog', { name: /把运营执行移出/ });
    await user.click(within(leave).getByRole('button', { name: '移出' }));
    expect(await screen.findByText('未关联组织。')).toBeInTheDocument();
    expect(screen.queryByText('当前版本暂不支持移出最后一个已关联组织。')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '加入组织' }));
    const dialog = screen.getByRole('dialog', { name: '把运营执行加入组织' });
    const select = within(dialog).getByLabelText('组织');
    expect(within(select).queryByRole('option', { name: '我的组织（个人）' })).not.toBeInTheDocument();
    await user.selectOptions(select, 'org-mobe-dev');
    expect(within(dialog).queryByRole('note')).toBeNull();
    expect(dialog).not.toHaveTextContent('审批功能');
    const submit = within(dialog).getByRole('button', { name: '加入组织' });
    expect(submit).toBeEnabled();
    await user.click(submit);
    expectUnavailableToast('加入组织暂不可用。');
    expect(submit).toBeEnabled();
    expect(screen.getByRole('dialog', { name: '把运营执行加入组织' })).toBeInTheDocument();
  });

  it('详情 → 所属组织：不再渲染发送 link 管理与最近被拒的消息', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, 'Agent');
    await user.click(card('agent-squire'));
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    expect(screen.queryByRole('list', { name: '可以发送的对象' })).toBeNull();
    expect(screen.queryByRole('button', { name: '添加可以发送的对象' })).toBeNull();
    expect(screen.queryByRole('button', { name: '收回' })).toBeNull();
    expect(screen.queryByRole('list', { name: '最近被拒的消息' })).toBeNull();
    expect(screen.getByRole('button', { name: '查看统计' })).toBeInTheDocument();
  });

  it('详情 → 迁移：检查通过后核对 7 项迁移单再发起；刷新后才能开始', async () => {
    const { user } = renderOrgScenario('migration');
    await openRail(user, 'Agent');
    await user.click(card('agent-writer'));
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    await user.click(screen.getByRole('button', { name: '迁移到组织内的机器' }));
    const wizard = screen.getByRole('dialog', { name: '迁移写作者' });
    expect(within(wizard).queryByRole('radio', { name: /lin-mbp/ })).toBeNull();
    expect(wizard).not.toHaveTextContent('暂不支持迁移到他人的机器');
    await user.click(within(wizard).getByRole('radio', { name: /yao-mini/ }));
    await user.click(within(wizard).getByRole('button', { name: '下一步：检查' }));
    expect(await within(wizard).findByText(/通过：目标机器在线/)).toBeInTheDocument();
    await user.click(within(wizard).getByRole('button', { name: '下一步：核对计划' }));
    expect(await within(wizard).findByText('工作目录')).toBeInTheDocument();
    // 发起前没有后端状态：显示“未发起”，不显示“等待目标方同意”。
    expect(within(wizard).getByText('未发起')).toBeInTheDocument();
    expect(within(wizard).queryByText('等待目标方同意')).not.toBeInTheDocument();
    await user.click(within(wizard).getByRole('button', { name: '发起' }));
    // 新迁移单的编号与已有的迁移单（MT-2026-1029-09）不同。
    expect(await screen.findByText(/迁移单 MT-2026-1030-\d+ 已发起：等待目标方同意/)).toBeInTheDocument();
    expect(screen.queryByText(/迁移单 MT-2026-1029-09/)).not.toBeInTheDocument();
    const start = screen.getByRole('button', { name: '开始迁移' });
    expect(start).toBeDisabled();
    await user.click(screen.getByRole('button', { name: '刷新' }));
    expect(await screen.findByText(/迁移单 MT-2026-1030-\d+ · 可以开始/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开始迁移' })).toBeEnabled();
  });
});

function OrgRefusalHarness({ messageId, preview }: {
  readonly messageId: string;
  readonly preview: NonNullable<ReturnType<typeof buildOrgDevPreview>>;
}) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => createEmptyState());
  const registry = createRouteRegistry(Object.values(ROUTE_REGISTRY.modules).map(module =>
    module.id === ROUTE_REGISTRY.pages.chat ? {
      ...module,
      pages: { ...module.pages, chat: () => <ChatRefusalHint messageId={messageId} targetId="agent-squire" dispatch={dispatch} /> },
    } : module,
  ));
  return (
    <OrgDomainProvider source={preview.source}>
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <AppShell registry={registry} state={state} dispatch={dispatch}
          agentSeed={preview.agentSeed} agentGateway={preview.agentGateway} />
      </GuiCapabilitiesProvider>
    </OrgDomainProvider>
  );
}

function renderOrgRefusal(messageId: string) {
  const user = userEvent.setup();
  const preview = buildOrgDevPreview('owner', { latencyMs: 0 });
  if (!preview) throw new Error('missing owner scenario');
  render(<OrgRefusalHarness messageId={messageId} preview={preview} />);
  return user;
}

describe('组织通信提示的修复入口', () => {
  it('没有共同组织：修复入口跳到 Agent 详情并预选对方所在组织', async () => {
    const user = renderOrgRefusal('org-chat-squire-2');
    expect(await screen.findByText('你和许沐没有共同组织。')).toBeInTheDocument();
    // 与输入区的“重试”配合：先修复，再手动重试。
    expect(screen.getByText('修复后点下方“重试”重新发送；不会自动重发。')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '把 Squire 加入许沐所在的组织' }));
    const dialog = await screen.findByRole('dialog', { name: '把 Squire 加入组织' });
    expect(within(dialog).getByLabelText('组织')).toHaveValue('org-acme-lab');
  });

  it('没有共同组织：所有者的邀请入口打开当前组织页的邀请页签', async () => {
    const user = renderOrgRefusal('org-chat-squire-2');
    expect(await screen.findByText('你和许沐没有共同组织。')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '邀请许沐加入组织' }));
    expect(await screen.findByRole('tab', { name: '邀请' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: '生成邀请链接' })).toBeInTheDocument();
  });

  it('观察期的组织策略提示：照常发送，入口打开该组织页，没有通信权限页签', async () => {
    const user = renderOrgRefusal('org-chat-squire-1');
    expect(
      await screen.findByText(/观察期：本条已照常送达；进入强制期后，同类消息会被拒绝。原因：组织 mobe-dev 的通信设置不允许这条消息。/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '查看 mobe-dev 的通信权限' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'mobe-dev' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '通信权限' })).toBeNull();
  });
});

describe('迁移：参与方在完成前都可以取消', () => {
  it('源端取消迁移先确认；返回不改变状态，确认后显示已取消', async () => {
    const { user } = renderOrgScenario('migration');
    await openRail(user, 'Agent');
    await user.click(card('agent-researcher'));
    await user.click(screen.getByRole('tab', { name: '所属组织' }));
    await user.click(screen.getByRole('button', { name: '取消迁移' }));
    const confirm = screen.getByRole('dialog', { name: '取消迁移单 MT-2026-1029-09？' });
    expect(within(confirm).queryByRole('button', { name: '取消' })).not.toBeInTheDocument();
    await user.click(within(confirm).getByRole('button', { name: '返回' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByText(/迁移单 MT-2026-1029-09 · 等待目标方同意/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '取消迁移' }));
    await user.click(
      within(screen.getByRole('dialog', { name: '取消迁移单 MT-2026-1029-09？' })).getByRole('button', { name: '确认取消迁移' }),
    );
    expect(await screen.findByText('上一张迁移单 MT-2026-1029-09：已取消')).toBeInTheDocument();
  });
});
