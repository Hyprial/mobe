/**
 * Decision record (ppx-v1, 2026-12-12):
 * - Pins the V1 device route contract for `provider-keys`: missing `ports.providers` is a denied read so the
 *   section stays hidden on overview and direct `provider-keys` routes fall back to the device overview.
 * - When `ports.providers` is admitted, the section uses the 「本机模型账号」 label (#1521; was 「模型服务商」), opens for the
 *   current device, calls the admitted list read, and preserves unavailable feedback for missing actions.
 * - Preserves current-device and authenticated-device access restrictions without fake secrets.
 */
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import type { ProviderAccountsApi, ProviderEntry } from '../../../src/features/model';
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

function providerApis(entries: readonly ProviderEntry[] = [
  {
    provider: 'alpha-provider',
    enabled: true,
    accounts: [{ accountId: 'acct-1', enabled: true }],
    keys: [{ keyId: 'key-1', enabled: true }],
  },
]): ProviderAccountsApi & { readonly list: ReturnType<typeof vi.fn> } {
  return {
    tools: { inspect: async ({ tool }) => ({ tool, state: 'installed', service: 'running', version: '0.1.6569',
      automatic: false, compatibility: 'supported', platform: 'Darwin/arm64' }) },
    list: vi.fn(async () => entries),
  };
}

function mount(
  route: DeviceRoute,
  overrides: {
    readonly authenticated?: boolean;
    readonly ports?: {
      readonly device: DeviceApis;
      readonly providers: ProviderAccountsApi | undefined;
      readonly platforms: Record<string, never>;
      readonly profile: Record<string, never>;
      readonly avatar: Record<string, never>;
    } | undefined;
  } = {},
) {
  const navigate = vi.fn();
  const hasPortsOverride = Object.prototype.hasOwnProperty.call(overrides, 'ports');
  const ctx = {
    shell: { navigate, openPanel: vi.fn(), openPopover: vi.fn(), closePopover: vi.fn() },
    capabilities: {},
    ports: hasPortsOverride
      ? overrides.ports
      : { device: deviceApis(), providers: undefined, platforms: {}, profile: {}, avatar: {} },
    canCall: () => false,
    authenticated: overrides.authenticated ?? true,
    route,
  } as unknown as RouteContext & { readonly route: DeviceRoute };
  const page = deviceModule.pages.device;
  if (!page) throw new Error('device page not registered');
  const rendered = renderWithNotifications(<>{page(ctx as never)}</>);
  return { navigate, ctx, ...rendered };
}

describe('device provider-keys V1 route', () => {
  it('hides the provider section on overview and falls back on direct denied routes when ports.providers is absent', async () => {
    const overview = mount({ page: 'device' });
    expect(await screen.findByRole('heading', { level: 1, name: 'desk' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '本机模型账号' })).toBeNull();
    overview.unmount();

    const direct = mount({ page: 'device', section: 'provider-keys' });
    expect(await screen.findByRole('heading', { level: 1, name: 'desk' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: '本机模型账号' })).toBeNull();
    expect(screen.queryByText('尚未读取模型服务商列表')).toBeNull();
    expect(screen.queryByRole('button', { name: '本机模型账号' })).toBeNull();
    direct.unmount();

    mount({ page: 'device', deviceId: 'dev-a', section: 'provider-keys' });
    expect(await screen.findByRole('heading', { level: 1, name: 'desk' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: '本机模型账号' })).toBeNull();
  });

  it('renames the visible provider section label to 本机模型账号 when ports.providers is admitted', async () => {
    const providers = providerApis();
    mount({ page: 'device' }, {
      ports: { device: deviceApis(), providers, platforms: {}, profile: {}, avatar: {} },
    });
    expect(await screen.findByRole('button', { name: '本机模型账号' })).toBeInTheDocument();
    expect(screen.queryByText('模型服务商 Key')).toBeNull();
  });

  it('opens the admitted provider page, calls list, and preserves unavailable feedback for missing actions', async () => {
    const providers = providerApis();
    mount({ page: 'device', section: 'provider-keys' }, {
      ports: { device: deviceApis(), providers, platforms: {}, profile: {}, avatar: {} },
    });
    expect(await screen.findByRole('heading', { level: 1, name: '本机模型账号' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();
    expect(providers.list).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expectUnavailableToast('添加本机模型账号暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByLabelText('Key')).toBeNull();
    expect(providers.list).toHaveBeenCalledTimes(1);
  });

  it('opens the admitted provider page for this device when addressed by its own deviceId', async () => {
    const providers = providerApis();
    mount({ page: 'device', deviceId: 'dev-a', section: 'provider-keys' }, {
      ports: { device: deviceApis(), providers, platforms: {}, profile: {}, avatar: {} },
    });
    expect(await screen.findByRole('heading', { level: 1, name: '本机模型账号' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /alpha-provider/ })).toBeInTheDocument();
    expect(providers.list).toHaveBeenCalledTimes(1);
  });

  it('preserves current-device restriction for remote devices even when ports.providers is admitted', async () => {
    const providers = providerApis();
    mount({ page: 'device', deviceId: 'dev-b', section: 'provider-keys' }, {
      ports: { device: deviceApis(), providers, platforms: {}, profile: {}, avatar: {} },
    });
    expect(await screen.findByRole('heading', { level: 1, name: 'laptop' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: '本机模型账号' })).toBeNull();
    expect(providers.list).not.toHaveBeenCalled();
    expect(screen.getByText('本机模型账号')).toBeInTheDocument();
    expect(screen.queryByText('模型服务商 Key')).toBeNull();
  });

  it('preserves the authenticated device gate and denied access boundary', () => {
    const { container, ctx } = mount({ page: 'device', section: 'provider-keys' }, { authenticated: false, ports: undefined });
    expect(deviceModule.available?.device?.(ctx as never)).toBe(false);
    expect(container.querySelector('h1')).toBeNull();
  });
});
