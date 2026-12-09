/*
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3, owner #19-#23):
 * the organisation page has no settings, invitation lists or migration tickets,
 * so the badge and in-page migration cases left with the old page. The chat
 * refusal entries now land on the new page by route.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ChatRefusalHint } from '../../../src/features/org';
import { OrgDomainProvider } from '../../../src/features/org/impl/domain/context';
import { buildOrgDevPreview } from '../../support/org-scenarios';
import { openRail, renderOrgScenario, stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

describe('组织概览', () => {
  it('组织概览不重复提供创建 Agent 操作', async () => {
    const { user } = renderOrgScenario('owner');
    await openRail(user, '组织');
    await screen.findByRole('tablist', { name: '组织页签' });
    expect(screen.queryByRole('button', { name: '在此组织新建 Agent' })).toBeNull();
    expect(screen.queryByRole('button', { name: '创建 Agent' })).toBeNull();
  });
});

describe('聊天被拒提示与组织页角标（GUI 重做 F 后聊天页没有侧栏入口，由场景默认打开）', () => {
  it('没有共同组织：保留重试提示，移除旧 Agent 详情的修复入口', () => {
    const { source } = buildOrgDevPreview('owner', { latencyMs: 0 })!;
    render(
      <OrgDomainProvider source={source}>
        <ChatRefusalHint messageId="org-chat-squire-2" targetId="agent-squire" dispatch={vi.fn()} />
      </OrgDomainProvider>,
    );
    expect(screen.getByText('修复后点下方“重试”重新发送；不会自动重发。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /加入许沐所在的组织/ })).toBeNull();
  });
  it('没有共同组织：所有者的邀请入口打开当前组织页的邀请页签', async () => {
    renderOrgScenario('owner');
    expect(await screen.findByText('你和许沐没有共同组织。')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: '邀请许沐加入组织' }));
    expect(await screen.findByRole('tab', { name: '邀请' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: '生成邀请链接' })).toBeInTheDocument();
  });

  it('观察期的组织策略提示：照常发送，入口打开该组织页，没有通信权限页签', async () => {
    const { user } = renderOrgScenario('owner');
    expect(
      await screen.findByText(/观察期：本条已照常送达；进入强制期后，同类消息会被拒绝。原因：组织 mobe-dev 的通信设置不允许这条消息。/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '查看 mobe-dev 的通信权限' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'mobe-dev' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '通信权限' })).toBeNull();
  });
});
