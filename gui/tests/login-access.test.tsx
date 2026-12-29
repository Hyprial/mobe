/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): signed out, 用户设置 opens with the sign-in block
 * (登录 mobe); signed in, the list offers 账号与登录 and logout asks through the shared confirmation (退出登录).
 * The device page needs the device ports, so without a connection its route is not entered and nothing is read.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { type AccountSnapshot } from '../src/features/account';
import type { GuiCapabilities } from '../src/app/capabilities';
import { OrgDomainProvider, UNWIRED_SOURCE, createUnwiredGateway, useOrgDomain, type OrgDomainSource } from '../src/features/org';
import { stubAccountActions } from './support/account-actions';

function accountCapabilities() {
  let authenticated = false;
  const snapshot = (): AccountSnapshot => ({
    account: authenticated ? { status: 'authenticated', owner: 'test@example.invalid' } : { status: 'unauthenticated' },
    device: { status: 'not-ready' },
  });
  const read = vi.fn(async () => []);
  const initializeDevice = vi.fn(async () => ({ status: 'ready' as const }));
  const capabilities: GuiCapabilities = {
    account: {
      ...stubAccountActions(), getAccountState: async () => snapshot(), initializeDevice,
      authenticateAccount: async () => { authenticated = true; return snapshot().account; },
      logoutAccount: async () => { authenticated = false; return { status: 'logged-out', message: '', snapshot: snapshot() }; },
    },
    platformIntegrations: { list: read } as unknown as GuiCapabilities['platformIntegrations'],
    agents: { list: read } as unknown as GuiCapabilities['agents'],
    chatTargets: read,
  };
  return { capabilities, read, initializeDevice };
}

it.each(['contacts', 'chat', 'org', 'feed'] as const)('keeps %s empty without mounting business controllers before login', async page => {
  const { capabilities, read } = accountCapabilities();
  const orgSource: OrgDomainSource = {
    initial: { ...UNWIRED_SOURCE.initial, status: 'loading' },
    createGateway: () => createUnwiredGateway(),
  };
  render(<App initialPage={page} capabilities={{ ...capabilities, orgSource }} />);
  expect(await screen.findByText('请先登录')).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: '立即加入' }));
  await user.click(screen.getByRole('button', { name: '去登录' }));
  expect(await screen.findByRole('button', { name: '登录 mobe' })).toBeInTheDocument();
});

it('does not enter the device route without a connection and reads nothing before login', async () => {
  const { capabilities, read, initializeDevice } = accountCapabilities();
  render(<App initialPage="device" capabilities={capabilities} />);
  expect(await screen.findByText('请先登录')).toBeInTheDocument();
  expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).not.toBe('device');
  expect(read).not.toHaveBeenCalled();
  expect(initializeDevice).not.toHaveBeenCalled();
});

it('shares login and logout receipts with navigation without retaining protected content', async () => {
  const { capabilities, read } = accountCapabilities();
  const user = userEvent.setup();
  render(<App initialPage="settings" capabilities={capabilities} />);
  await screen.findByText('未登录');
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  expect(screen.queryByRole('menuitem', { name: '退出本机登录' })).not.toBeInTheDocument();
  await user.keyboard('{Escape}');
  await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
  await screen.findByRole('button', { name: '账号与登录' });
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  expect(screen.getByRole('menuitem', { name: '退出本机登录' })).toBeInTheDocument();
  await user.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
  await user.click(await screen.findByRole('button', { name: '退出登录' }));
  expect(await screen.findByRole('button', { name: '立即加入' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: '登录 mobe' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '账号与登录' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  expect(screen.queryByRole('menuitem', { name: '退出本机登录' })).not.toBeInTheDocument();
  await user.keyboard('{Escape}');
  await user.click(screen.getByRole('button', { name: '我的账号' }));
  await user.click(screen.getByRole('menuitem', { name: /^通讯录/ }));
  expect(await screen.findByText('请先登录')).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

it('keeps the login gate on the default chat page', async () => {
  const { capabilities, read } = accountCapabilities();
  render(<App capabilities={capabilities} />);
  expect(await screen.findByText('请先登录')).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

it('refreshes organization reads after each confirmed login', async () => {
  const { capabilities } = accountCapabilities();
  const refresh = vi.fn(createUnwiredGateway().refresh);
  const orgSource = {
    initial: UNWIRED_SOURCE.initial, autoload: true,
    createGateway: () => ({ ...createUnwiredGateway(), refresh }),
  };
  const user = userEvent.setup();
  render(<App initialPage="settings" capabilities={{ ...capabilities, orgSource }} />);
  await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  await user.click(await screen.findByRole('button', { name: '账号与登录' }));
  await user.click(await screen.findByRole('button', { name: '退出本机登录' }));
  await user.click(await screen.findByRole('button', { name: '退出登录' }));
  await user.click(await screen.findByRole('button', { name: '立即加入' }));
  await user.click(await screen.findByRole('button', { name: '去登录' }));
  await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
  await user.click(await screen.findByRole('button', { name: '账号与登录' }));
  await screen.findByText('test@example.invalid（本机账号）');
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
});

it('drops late organization updates from an earlier login even when the source is reused', () => {
  const deliveries: Array<() => void> = [];
  const source: OrgDomainSource = {
    initial: UNWIRED_SOURCE.initial,
    createGateway: store => {
      deliveries.push(() => store.update(value => ({ ...value, currentOrgId: 'late-old-account' })));
      return createUnwiredGateway();
    },
  };
  function Probe() { return <p>{useOrgDomain().snapshot.currentOrgId ?? 'empty'}</p>; }
  const view = render(<OrgDomainProvider source={source} externalSnapshot={source.initial}><Probe /></OrgDomainProvider>);
  view.rerender(<OrgDomainProvider source={UNWIRED_SOURCE} externalSnapshot={UNWIRED_SOURCE.initial}><Probe /></OrgDomainProvider>);
  view.rerender(<OrgDomainProvider source={source} externalSnapshot={source.initial}><Probe /></OrgDomainProvider>);
  act(() => deliveries[0]());
  expect(screen.getByText('empty')).toBeInTheDocument();
  expect(screen.queryByText('late-old-account')).toBeNull();
});
