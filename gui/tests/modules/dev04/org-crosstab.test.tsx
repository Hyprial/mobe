/*
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3, owner #19-#23):
 * the organisation page has no settings, invitation lists or migration tickets,
 * so the badge and in-page migration cases left with the old page. The refusal
 * tests mount the hint in the shell to exercise its organisation routes.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer } from 'react';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider } from '../../../src/app/capabilities';
import { createRouteRegistry, ROUTE_REGISTRY } from '../../../src/app/routes';
import { ChatRefusalHint, OrgDomainProvider } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
import { buildOrgDevPreview } from '../../support/org-scenarios';
import { openRail, renderOrgScenario, stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

const REFUSAL_CAPABILITIES = {
  ...AUTHENTICATED_TEST_CAPABILITIES,
  chatTargets: async () => [],
  agents: { list: async () => [] },
};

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
      <GuiCapabilitiesProvider value={REFUSAL_CAPABILITIES}>
        <AppShell registry={registry} state={state} dispatch={dispatch} />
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

describe('组织概览', () => {
  it('组织概览不重复提供创建 Agent 操作', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, '组织');
    await screen.findByRole('tablist', { name: '组织页签' });
    expect(screen.queryByRole('button', { name: '在此组织新建 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '创建 Agent' })).toBeNull();
  });
});

describe('组织通信提示的修复入口', () => {
  it('没有共同组织：保留重试提示，移除旧 Agent 详情的修复入口', async () => {
    renderOrgRefusal('org-chat-squire-2');
    expect(await screen.findByText('你和许沐没有共同组织。')).toBeInTheDocument();
    expect(screen.getByText('修复后点下方“重试”重新发送；不会自动重发。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /加入许沐所在的组织/ })).toBeNull();
  });

  it('没有共同组织：所有者的邀请入口打开当前组织页的邀请页签', async () => {
    const user = renderOrgRefusal('org-chat-squire-2');
    expect(await screen.findByText('你和许沐没有共同组织。')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '邀请许沐加入组织' }));
    expect(await screen.findByRole('tab', { name: '邀请' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: '生成邀请链接' })).toBeInTheDocument();
  });

  it('观察期的组织策略提示：照常发送，入口打开该组织页，没有通信权限页签', async () => {
    const { click } = renderOrgRefusal('org-chat-squire-1');
    expect(
      await screen.findByText(/观察期：本条已照常送达；进入强制期后，同类消息会被拒绝。原因：组织 mobe-dev 的通信设置不允许这条消息。/),
    ).toBeInTheDocument();
    await click(screen.getByRole('button', { name: '查看 mobe-dev 的通信权限' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'mobe-dev' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '通信权限' })).toBeNull();
  });
});
