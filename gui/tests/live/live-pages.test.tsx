/**
 * Decision record (GUI rework P1 layer G, 2026-12-09): the legacy live chat page, its runtime and the App
 * `liveClient` input are deleted; chat reads and sends only through the capabilities and the one chat view.
 * The history and unknown-result lookup case moved with that path (send recovery is asserted in
 * tests/chat-channels/chat-send-recovery.test.tsx). What stays here is that the settings page offers no Agent
 * settings without a credential or platform port, and that nothing turns a legacy live bridge back on.
 * jsdom evidence only: it does not prove a real daemon or browser.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';
import { App } from '../../src/App';

it('has no Agent 设置 entry when the host has no credential or platform port', async () => {
  render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} initialPage="settings" />);
  fireEvent.click(screen.getByRole('button', { name: '我的账号' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '用户设置' })).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: 'Agent 设置' })).toBeNull();
  expect(screen.queryByRole('heading', { name: '凭据设置' })).toBeNull();
  expect(screen.queryByRole('heading', { name: '平台接入' })).toBeNull();
  expect(document.querySelector('.page-connections')).toBeNull();
});
it('does not enable the legacy live bridge from production mode', () => {
  vi.stubEnv('PROD', true);
  const request = vi.fn();
  vi.stubGlobal('fetch', request);
  try {
    render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
    expect(screen.queryByText('正在连接聊天服务…')).not.toBeInTheDocument();
    expect(screen.queryByText(/本机服务/)).not.toBeInTheDocument();
    expect(request).not.toHaveBeenCalled();
  } finally { vi.unstubAllGlobals(); vi.unstubAllEnvs(); }
});
it('does not enable the legacy live bridge from a compiled flag', () => {
  vi.stubGlobal('__MOBE_LIVE_ENABLED__', true);
  const request = vi.fn();
  vi.stubGlobal('fetch', request);
  try {
    render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
    expect(screen.queryByText('正在连接聊天服务…')).not.toBeInTheDocument();
    expect(request).not.toHaveBeenCalled();
  } finally { vi.unstubAllGlobals(); vi.unstubAllEnvs(); }
});
