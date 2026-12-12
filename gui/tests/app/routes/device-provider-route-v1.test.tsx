/**
 * Decision record (ppx-v1, 2026-12-12):
 * - Pins the V1 device route contract for `provider-keys`: visible heading and device-page label rename to
 *   「模型服务商」, unqueried view when the list port is absent, and preservation of current-device and
 *   authenticated-device access restrictions.
 */
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import { type DeviceApis, type DeviceRecord } from '../../../src/features/settings';
import type { GuiRoute } from '../../../src/state/routes';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

type DeviceRoute = Extract<GuiRoute, { page: 'device' }>;

function record(deviceId: string, name: string, current: boolean): DeviceRecord {
  return {
    deviceId,
    name,
    current,
    agentCount: 0,
    lastSeenAtMs: null,
    platform: 'linux',
    presence: 'online',
    startedAtMs: null,
    version: null,
  };
}

function deviceApis(): DeviceApis {
  return {
    devices: vi.fn(async () => [record('dev-a', 'desk', true), record('dev-b', 'laptop', false)]),
    status: vi.fn(async () => ({ phase: 'serving' as const, running: true as const, version: '2.0.0' })),
  };
}

function mount(route: DeviceRoute, overrides: Partial<Record<'authenticated' | 'ports', unknown>> = {}) {
  const navigate = vi.fn();
  const ctx = {
    shell: { navigate, openPanel: vi.fn(), openPopover: vi.fn(), closePopover: vi.fn() },
    capabilities: {},
    ports: { device: deviceApis(), providers: undefined, platforms: {}, profile: {}, avatar: {} },
    canCall: () => false,
    authenticated: true,
    route,
    ...overrides,
  } as unknown as RouteContext & { readonly route: DeviceRoute };
  const page = deviceModule.pages.device;
  if (!page) throw new Error('device page not registered');
  const rendered = renderWithNotifications(<>{page(ctx as never)}</>);
  return { navigate, ctx, ...rendered };
}

describe('device provider-keys V1 route', () => {
  it('renames the visible provider section label to 模型服务商', async () => {
    mount({ page: 'device' });
    expect(await screen.findByRole('button', { name: '模型服务商' })).toBeInTheDocument();
    expect(screen.queryByText('模型服务商 Key')).toBeNull();
  });

  it('opens the provider page with visible unqueried state when the list port is absent', async () => {
    mount({ page: 'device', section: 'provider-keys' });
    expect(await screen.findByRole('heading', { level: 1, name: '模型服务商' })).toBeInTheDocument();
    expect(screen.getByText('尚未读取模型服务商列表')).toBeInTheDocument();
    expect(screen.queryByRole('listitem')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expectUnavailableToast('读取模型服务商列表暂不可用。');
  });

  it('opens the provider page for this device when addressed by its own deviceId', async () => {
    mount({ page: 'device', deviceId: 'dev-a', section: 'provider-keys' });
    expect(await screen.findByRole('heading', { level: 1, name: '模型服务商' })).toBeInTheDocument();
    expect(screen.getByText('尚未读取模型服务商列表')).toBeInTheDocument();
  });

  it('preserves current-device restriction for remote devices and shows renamed 模型服务商 label', async () => {
    mount({ page: 'device', deviceId: 'dev-b', section: 'provider-keys' });
    expect(await screen.findByRole('heading', { level: 1, name: 'laptop' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: '模型服务商' })).toBeNull();
    expect(screen.queryByText('尚未读取模型服务商列表')).toBeNull();
    expect(screen.getByText('模型服务商')).toBeInTheDocument();
    expect(screen.queryByText('模型服务商 Key')).toBeNull();
  });

  it('preserves the authenticated device gate and denied access boundary', () => {
    const { container, ctx } = mount({ page: 'device', section: 'provider-keys' }, { authenticated: false, ports: undefined });
    expect(deviceModule.available?.device?.(ctx as never)).toBe(false);
    expect(container.querySelector('h1')).toBeNull();
  });
});
