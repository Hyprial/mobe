/*
 * Decision record (GUI rework P4, critic-509 M1 and m5, 2026-12-09; P4-plan §1.7, §5.1):
 * - The device module is rendered from a hand-built route context, so the route's own decisions are pinned
 *   without the shell: which sections open, and where a section row navigates.
 * - A route that names this machine by its id is this machine: its sections open (a P5 deep link such as
 *   { page: 'device', deviceId, section: 'platforms' } lands on the section), and its section rows navigate to
 *   the id-less section route. A route that names another device shows that device's page, never a section.
 */
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { deviceModule } from '../../../src/app/routes/device';
import type { RouteContext } from '../../../src/app/routes/types';
import type { DeviceApis, DeviceRecord } from '../../../src/features/settings';
import type { GuiRoute } from '../../../src/state/routes';
import { expectUnavailableToast, renderWithNotifications } from '../../support/notify-harness';

type DeviceRoute = Extract<GuiRoute, { page: 'device' }>;

function record(deviceId: string, name: string, current: boolean): DeviceRecord {
  return { deviceId, name, current, agentCount: 0, lastSeenAtMs: null, platform: 'linux', presence: 'online', startedAtMs: null, version: null };
}

function deviceApis(): DeviceApis {
  return {
    devices: vi.fn(async () => [record('dev-a', 'desk', true), record('dev-b', 'laptop', false)]),
    status: vi.fn(async () => ({ phase: 'serving' as const, running: true as const, version: '2.0.0' })),
    diagnostic: vi.fn(async () => {
      throw new Error('not read in this test');
    }),
  };
}

function mount(route: DeviceRoute, inspect?: ReturnType<typeof vi.fn>) {
  const navigate = vi.fn();
  const ctx = {
    shell: { navigate, openPanel: vi.fn(), openPopover: vi.fn(), closePopover: vi.fn() },
    capabilities: {},
    ports: { device: deviceApis(), providers: inspect ? { tools: { inspect } } : undefined, platforms: {}, profile: {}, avatar: {} },
    canCall: () => false,
    authenticated: true,
    route,
  } as unknown as RouteContext & { readonly route: DeviceRoute };
  const page = deviceModule.pages.device;
  if (!page) throw new Error('device page not registered');
  renderWithNotifications(<>{page(ctx as never)}</>);
  return { navigate };
}

describe('device route module', () => {
  it('opens dependency management on demand on this device', async () => {
    const inspect = vi.fn().mockRejectedValue(new Error('unavailable'));
    mount({ page: 'device', deviceId: 'dev-a' }, inspect);
    const open = await screen.findByRole('button', { name: '第三方依赖' });
    expect(inspect).not.toHaveBeenCalled();
    await userEvent.click(open);
    expect(await screen.findByText('Magpie')).toBeInTheDocument();
    expect(inspect.mock.calls.map(([request]) => request.tool)).toEqual(['magpie', 'codex', 'claude', 'pi', 'agy']);
  });

  it('does not offer local installs when viewing another machine', async () => {
    const inspect = vi.fn();
    mount({ page: 'device', deviceId: 'dev-b' }, inspect);
    await screen.findByRole('heading', { level: 1, name: 'laptop' });
    expect(screen.queryByRole('button', { name: '第三方依赖' })).toBeNull();
    expect(inspect).not.toHaveBeenCalled();
  });

  it('keeps restart on the current device and reports a refusal without starting a transition', async () => {
    mount({ page: 'device' });
    await userEvent.click(await screen.findByRole('button', { name: '重启 daemon' }));
    expectUnavailableToast('重启服务暂不可用。');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens a section of this machine when the route names it by its id', async () => {
    mount({ page: 'device', deviceId: 'dev-a', section: 'diagnostics' });
    expect(await screen.findByRole('heading', { level: 1, name: '运行诊断' })).toBeInTheDocument();
  });

  it('opens a section of this machine when the route names no device', async () => {
    mount({ page: 'device', section: 'diagnostics' });
    expect(await screen.findByRole('heading', { level: 1, name: '运行诊断' })).toBeInTheDocument();
  });

  it('shows another device\'s page, not the section, when the route names that device', async () => {
    mount({ page: 'device', deviceId: 'dev-b', section: 'diagnostics' });
    expect(await screen.findByRole('heading', { level: 1, name: 'laptop' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: '运行诊断' })).toBeNull();
  });

  it('sends a section row of this machine, reached by its id, to the section route', async () => {
    const user = userEvent.setup();
    const { navigate } = mount({ page: 'device', deviceId: 'dev-a' });
    await user.click(await screen.findByRole('button', { name: /运行诊断/ }));
    expect(navigate).toHaveBeenCalledWith({ page: 'device', section: 'diagnostics' });
  });
});
