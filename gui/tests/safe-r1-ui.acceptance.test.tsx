/*
 * Decision record (GUI rework F, 2026-12-08): the product surface is the new shell's `.app-frame`
 * (sidebar, main area, object panel and the popovers it hosts). The per-page sweep visits every
 * destination the shell offers: the ＋ menu's items, the sidebar's 动态 and the account menu's 用户设置.
 * A destination the shell does not offer is skipped, not forced (critic-486 m8, 2026-12-09): the ＋ items
 * that lead to a placeholder page and the sidebar's 动态 are not offered until their slices build them.
 * The development data-source notice is rendered by dev tooling outside that frame.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { afterEach, vi } from 'vitest';
import { FixtureApp } from '../src/dev/FixtureApp';
import { createFixtureAccountActions } from '../src/dev/fixtures/fixture-state';
import { openFromPlus, openPlus, PLUS, type PlusDestination } from './support/shell-navigation';
import { DevDataSourceNotice } from '../src/dev';

const PRODUCT_ONLY_COPY = /演示|样例|fixture|占位服务/i;

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderApp(): void {
  vi.stubGlobal(
    'fetch',
    vi.fn(() => new Promise(() => undefined)),
  );
  render(
    <FixtureApp
      dataMode="fixture"
      capabilities={{ account: createFixtureAccountActions(), agents: { list: async () => [] } }}
    />,
  );
}

function productSurface(): HTMLElement {
  const surface = document.querySelector<HTMLElement>('.app-frame');
  if (!surface) throw new Error('missing app frame');
  return surface;
}

function expectProductSurfaceHasNoPreviewCopy() {
  expect(productSurface().textContent ?? '').not.toMatch(PRODUCT_ONLY_COPY);
}

describe('safe R1 product surface', () => {
  it('does not present local task, decision, or board fixtures as real state', () => {
    renderApp();

    expect(screen.queryByText('进行中任务')).not.toBeInTheDocument();
    expect(screen.queryByText('待你决定')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: '当前看板' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('还没有安排')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无进行中的事项')).not.toBeInTheDocument();
    expect(screen.queryByText('1 个连接等待处理。')).not.toBeInTheDocument();
  });

  it('does not present local test agents or messages as real product state', async () => {
    renderApp();

    expect(screen.queryByText('可用 Agent')).not.toBeInTheDocument();
    expect(screen.queryByTestId('recent-conversation')).not.toBeInTheDocument();
    expect(screen.queryByText('下午好，佳佳。有什么需要处理的？')).not.toBeInTheDocument();

    expect(productSurface()).not.toHaveTextContent('可用 Agent');
    expect(productSurface()).not.toHaveTextContent('可用状态');
    expect(productSurface()).not.toHaveTextContent('下午好，佳佳。有什么需要处理的？');
    expect(await screen.findByText('当前连接不能读取对话。')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('list', { name: '消息' })).not.toBeInTheDocument();
  });

  it('keeps the development data-source notice outside the product frame', () => {
    render(
      <>
        <FixtureApp dataMode="fixture" />
        <DevDataSourceNotice />
      </>,
    );

    const notice = screen.getByRole('note', { name: '开发预览数据来源' });
    expect(notice).toHaveTextContent('本地测试数据');
    expect(notice.closest('.app-frame')).toBeNull();
  });

  it('moves settings out of the sidebar destinations and into the account menu', async () => {
    const user = userEvent.setup();
    renderApp();

    const sidebar = screen.getByRole('navigation', { name: '侧栏' });
    expect(within(sidebar).queryByRole('button', { name: '用户设置' })).not.toBeInTheDocument();
    const menu = await openPlus(user);
    expect(within(menu).getByRole('menuitem', { name: /^通讯录/ })).toBeInTheDocument();
    expect(within(menu).queryByRole('menuitem', { name: /设置/ })).toBeNull();
    await user.keyboard('{Escape}');

    await user.click(screen.getByRole('button', { name: '我的账号' }));
    const accountMenu = screen.getByRole('menu', { name: '账号' });
    expect(within(accountMenu).getAllByRole('menuitem').map((item) => item.textContent?.trim())).toEqual(['退出本机登录']);
    expect(within(accountMenu).getByRole('button', { name: '用户设置' })).toHaveTextContent('设置');

    await user.click(within(accountMenu).getByRole('button', { name: '用户设置' }));
    expect(screen.getByRole('heading', { level: 1, name: '用户设置' })).toBeInTheDocument();
  });

  it('keeps preview-only wording outside every product page', async () => {
    const user = userEvent.setup();
    renderApp();

    expectProductSurfaceHasNoPreviewCopy();

    await openFromPlus(user, 'contacts');
    expect(screen.getByRole('heading', { level: 1, name: '通讯录' })).toBeInTheDocument();
    expectProductSurfaceHasNoPreviewCopy();

    const destinations = (Object.keys(PLUS) as PlusDestination[]).filter((destination) => destination !== 'contacts');
    for (const destination of destinations) {
      const menu = await openPlus(user);
      const offered = within(menu).queryByRole('menuitem', { name: PLUS[destination] }) !== null;
      await user.keyboard('{Escape}');
      if (!offered) continue;
      await openFromPlus(user, destination);
      expectProductSurfaceHasNoPreviewCopy();
    }

    const feed = screen.queryByRole('button', { name: '动态' });
    if (feed) {
      await user.click(feed);
      expectProductSurfaceHasNoPreviewCopy();
    }
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('button', { name: '用户设置' }));
    expectProductSurfaceHasNoPreviewCopy();
  });

  it('keeps the chat page inside the full main workspace', async () => {
    renderApp();

    const main = screen.getByRole('main');
    const chat = within(main).queryByRole('heading', { level: 1, name: '聊天' });
    expect(chat).not.toBeNull();
    expect(main.querySelector('[data-page="chat"]')).not.toBeNull();
    expect(main).toHaveClass('app-main');
    expect(main.querySelector('.card [data-page="chat"]')).toBeNull();
  });
});
