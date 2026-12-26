/**
 * What the phone and the computer show over one method table, and what a phone shows on an old computer
 * (#2429, 2026-12-24).
 *
 * - The phone differs from the computer in three things only: it has the 「电脑」 block, and it has neither 「连接手机」
 *   nor signing the computer out. The desktop launcher is no page; the mobile boundary check keeps it out.
 * - An old computer still sends the method list of `admission.py`. Nothing new may appear there, and no method outside
 *   that list may be sent.
 */
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { GuiRoute } from '../../../src/state/routes';
import { ORG, mountComputer, mountPhone, oldMethods, openMenu, press, shownPage, sidebar, type MountOptions } from './support';

const ROUTES: readonly GuiRoute[] = [
  { page: 'chat' }, { page: 'chat-new' }, { page: 'group-new' }, { page: 'contacts' }, { page: 'agent-create' },
  { page: 'agent-edit', agentId: 'a.workeraaaaaaaaaaaaaaaaaaaa' }, { page: 'avatar', subject: { kind: 'user' } },
  { page: 'feed' }, { page: 'notifications' }, { page: 'device' }, { page: 'settings' }, { page: 'org', orgId: ORG },
  { page: 'org-manage', orgId: ORG },
];
const PAGES = ROUTES.map(route => route.page);

async function landing(mount: (options: MountOptions) => Promise<unknown>, route: GuiRoute, options: MountOptions = {}) {
  await mount({ ...options, route });
  let previous: string | null = null;
  await waitFor(() => {
    const now = shownPage();
    const steady = now !== null && now === previous;
    previous = now;
    expect(steady).toBe(true);
  }, { interval: 60 });
  const page = shownPage();
  cleanup();
  return page;
}

async function pagesOf(mount: (options: MountOptions) => Promise<unknown>, options?: MountOptions) {
  const shown: (string | null)[] = [];
  for (const route of ROUTES) shown.push(await landing(mount, route, options));
  return shown;
}

describe('pages of the phone and the computer', () => {
  it('sees the same method table on both sides', async () => {
    const phone = await mountPhone();
    cleanup();
    const computer = await mountComputer();
    expect(phone.methods).toEqual(computer.methods);
  });

  it('shows every page on both sides', async () => {
    expect(await pagesOf(mountComputer)).toEqual(PAGES);
    expect(await pagesOf(mountPhone)).toEqual(PAGES);
  }, 60_000);

  it('shows 「连接手机」 on the computer only', async () => {
    await mountComputer({ route: { page: 'device' } });
    expect(await screen.findByRole('button', { name: /^连接手机/ })).toBeInTheDocument();
    cleanup();
    await mountPhone({ route: { page: 'device' } });
    await screen.findByRole('button', { name: /^网络代理/ });
    expect(screen.queryByRole('button', { name: /^连接手机/ })).toBeNull();
  });

  it('shows the 「电脑」 block on the phone only', async () => {
    await mountComputer();
    fireEvent.click(await sidebar().findByRole('button', { name: /^设备/ }));
    expect(await screen.findByRole('list', { name: '设备列表' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '电脑' })).toBeNull();
    cleanup();
    await mountPhone();
    fireEvent.click(await sidebar().findByRole('button', { name: /^设备/ }));
    expect(await screen.findByRole('region', { name: '电脑' })).toHaveTextContent('Target PC');
  });

  it('signs the computer out on the computer only', async () => {
    const route: GuiRoute = { page: 'settings', section: 'account' };
    await mountComputer({ route });
    expect(await screen.findByRole('button', { name: '退出本机登录' })).toBeInTheDocument();
    cleanup();
    const phone = await mountPhone({ route });
    await phone.expectCall('onboarding.status');
    await screen.findByRole('button', { name: '刷新账号状态' });
    expect(screen.queryByRole('button', { name: '退出本机登录' })).toBeNull();
    expect(phone.called('auth.logout')).toEqual([]);
  });
});

describe('phone on an old computer', () => {
  it('shows the pages it showed before and no other', async () => {
    const before = new Set<string>(['chat', 'chat-new', 'avatar', 'feed', 'notifications', 'device', 'settings']);
    expect(await pagesOf(mountPhone, { oldComputer: true })).toEqual(PAGES.map(page => (before.has(page) ? page : 'chat')));
  }, 60_000);

  it('adds no entry and sends only the methods of the old list', async () => {
    const phone = await mountPhone({ oldComputer: true, route: { page: 'device' } });
    await phone.expectCall('conversations.list');
    await screen.findByRole('button', { name: /^网络代理/ });
    for (const name of ['新建', '服务', '当前组织，点击切换', '第三方依赖', '平台接入', '运行诊断', '服务更新与迁移记录']) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
    expect(screen.queryByRole('button', { name: /^连接手机/ })).toBeNull();
    const menu = await openMenu('我的账号');
    expect(menu.queryByRole('menuitem', { name: '通讯录' })).toBeNull();
    await press('用户设置');
    await waitFor(() => expect(shownPage()).toBe('settings'));
    const allowed = new Set(oldMethods());
    expect(phone.calls.filter(call => !allowed.has(call.method))).toEqual([]);
  });
});
