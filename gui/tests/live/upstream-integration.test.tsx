/**
 * Decision record (GUI rework P1 layer G, 2026-12-09): the legacy live runtime (`useLiveRuntime`, the App
 * `liveClient` input) is deleted, and with it the rule that a live runtime hides injected development seeds.
 * The cases that drove a live host's chat history, or checked that live mode suppressed seeds, went with that
 * code; a connected backend never suppressed seeds and is unchanged. What stays: the development preview
 * composition renders from fixtures without any request, and with no adapter port the settings page has no
 * Agent settings or platform-integration module.
 * jsdom evidence only: it does not prove a real daemon or browser.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from '../../src/App';
import { LinkedPreviewComposition } from '../support/linked-composition';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';

it('keeps explicit development preview composition on fixtures', async () => {
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
  try {
    render(<LinkedPreviewComposition />);
    expect(fetcher).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '聊天', level: 1 })).toBeInTheDocument();
  } finally { vi.unstubAllGlobals(); }
});
it('has no Agent 设置 entry rather than presenting fixture model rows without a model port', async () => {
  render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
  fireEvent.click(screen.getByRole('button', { name: '我的账号' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '用户设置' })).toBeInTheDocument());
  expect(screen.queryByRole('menuitem', { name: 'Agent 设置' })).toBeNull();
  expect(document.querySelector('.page-connections')).toBeNull();
  expect(screen.queryByRole('heading', { name: '凭据设置' })).toBeNull();
  expect(screen.queryByRole('button', { name: '添加 Key' })).toBeNull();
  expect(screen.queryByText('主模型服务')).not.toBeInTheDocument();
});
it('has no Agent 设置 entry and no platform-integration module when the host has no adapter port', async () => {
  render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
  fireEvent.click(screen.getByRole('button', { name: '我的账号' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '用户设置' })).toBeInTheDocument());
  expect(screen.queryByRole('menuitem', { name: 'Agent 设置' })).toBeNull();
  expect(document.querySelector('.page-connections')).toBeNull();
  expect(screen.queryByRole('heading', { name: '平台接入' })).toBeNull();
  expect(screen.queryByText('飞书已连接')).not.toBeInTheDocument();
});
