/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4, §2.2): the devices popover is driven through
 * its controller and view together. The list comes from user.device.list when that port exists, otherwise from
 * daemon.status and agent.list for this machine only. There is no 「添加设备」 control (owner ruling 31).
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { connectContractMock } from '../../../../src/dev/contract-mock/index.ts';
import {
  DevicesPopoverView,
  createDeviceApis,
  useDeviceLabel,
  useDevicesController,
  type DeviceApis,
  type DeviceRecord,
} from '../../../../src/features/settings';

const HOUR = 3_600_000;

function record(overrides: Partial<DeviceRecord> & Pick<DeviceRecord, 'deviceId' | 'name'>): DeviceRecord {
  return {
    agentCount: 1,
    current: false,
    lastSeenAtMs: null,
    platform: 'linux',
    presence: 'online',
    startedAtMs: null,
    version: null,
    ...overrides,
  };
}

function Popover({ apis, onOpenDevice }: { readonly apis: DeviceApis; readonly onOpenDevice: (id: string | null) => void }) {
  const { model, actions } = useDevicesController(apis, onOpenDevice);
  return <DevicesPopoverView model={model} actions={actions} />;
}

function Label({ apis }: { readonly apis: DeviceApis | undefined }) {
  return <output>{useDeviceLabel(apis) ?? '(none)'}</output>;
}

describe('devices popover', () => {
  it('lists the Contract Mock devices with the current one first and one settings control per row', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'user.device.list': 'three-devices' } });
    const apis = createDeviceApis({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
    const onOpenDevice = vi.fn();
    render(<Popover apis={apis} onOpenDevice={onOpenDevice} />);
    const list = await screen.findByRole('list', { name: '设备列表' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('studio');
    expect(rows[0]).toHaveTextContent('当前');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(/^我的设备 3 台 · \d 在线$/);
    for (const row of rows) expect(within(row).getAllByRole('button')).toHaveLength(1);
    await userEvent.click(within(rows[0]!).getByRole('button', { name: 'studio 的设置' }));
    expect(onOpenDevice).toHaveBeenLastCalledWith(null);
    expect(screen.queryByText('添加设备')).toBeNull();
  });

  it('opens a remote device by id and shows when an offline device was last seen', async () => {
    const now = Date.now();
    const apis: DeviceApis = {
      devices: vi.fn(async () => [
        record({ deviceId: 'dev-b', name: 'laptop', presence: 'offline', lastSeenAtMs: now - 2 * HOUR }),
        record({ deviceId: 'dev-a', name: 'desk', current: true, agentCount: 2 }),
      ]),
    };
    const onOpenDevice = vi.fn();
    render(<Popover apis={apis} onOpenDevice={onOpenDevice} />);
    const list = await screen.findByRole('list', { name: '设备列表' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('desk');
    expect(rows[0]).toHaveTextContent('Linux · 2 个 Agent');
    expect(rows[1]).toHaveTextContent(/离线 · 上次在线 (今天|昨天) \d\d:\d\d/);
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('我的设备 2 台 · 1 在线');
    await userEvent.click(within(rows[1]!).getByRole('button', { name: 'laptop 的设置' }));
    expect(onOpenDevice).toHaveBeenLastCalledWith('dev-b');
  });

  it('falls back to this machine when the device list port is absent', async () => {
    const apis: DeviceApis = {
      status: vi.fn(async () => ({ phase: 'serving' as const, running: true as const, version: '1.2.3' })),
      agents: vi.fn(async () => [{ agentId: 'a', name: 'A', running: true }, { agentId: 'b', name: 'B', running: false }]),
    };
    render(<Popover apis={apis} onOpenDevice={vi.fn()} />);
    const list = await screen.findByRole('list', { name: '设备列表' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent('这台设备');
    expect(rows[0]).toHaveTextContent('版本 1.2.3 · 2 个 Agent');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('我的设备');
  });

  it('leaves out the part of the fallback subtitle whose read failed', async () => {
    const apis: DeviceApis = {
      status: vi.fn(async () => { throw new Error('down'); }),
      agents: vi.fn(async () => [{ agentId: 'a', name: 'A', running: true }]),
    };
    render(<Popover apis={apis} onOpenDevice={vi.fn()} />);
    const list = await screen.findByRole('list', { name: '设备列表' });
    expect(within(list).getByRole('listitem')).toHaveTextContent('1 个 Agent');
    expect(within(list).getByRole('listitem')).not.toHaveTextContent('版本');
  });

  it('shows this machine online only when the daemon status read answered', async () => {
    const answered: DeviceApis = { status: vi.fn(async () => ({ phase: 'serving' as const, running: true as const, version: '1.2.3' })) };
    const { unmount } = render(<Popover apis={answered} onOpenDevice={vi.fn()} />);
    const list = await screen.findByRole('list', { name: '设备列表' });
    expect(within(list).getByRole('listitem').querySelector('.device-dot')).toHaveAttribute('data-presence', 'online');
    unmount();
    const failed: DeviceApis = {
      status: vi.fn(async () => { throw new Error('down'); }),
      agents: vi.fn(async () => [{ agentId: 'a', name: 'A', running: true }]),
    };
    render(<Popover apis={failed} onOpenDevice={vi.fn()} />);
    const after = await screen.findByRole('list', { name: '设备列表' });
    expect(within(after).getByRole('listitem').querySelector('.device-dot')).toHaveAttribute('data-presence', 'unknown');
  });

  it('reports a failed list read and reads again on 重试', async () => {
    const devices = vi.fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce([record({ deviceId: 'dev-a', name: 'desk', current: true })]);
    render(<Popover apis={{ devices }} onOpenDevice={vi.fn()} />);
    expect(await screen.findByText('设备列表读取失败')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByRole('list', { name: '设备列表' })).toHaveTextContent('desk');
    expect(devices).toHaveBeenCalledTimes(2);
  });

  it('names the sidebar device after the current record and gives nothing without a list', async () => {
    const apis: DeviceApis = { devices: vi.fn(async () => [record({ deviceId: 'dev-a', name: 'desk', current: true })]) };
    const { unmount } = render(<Label apis={apis} />);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('desk'));
    unmount();
    render(<Label apis={undefined} />);
    expect(screen.getByRole('status')).toHaveTextContent('(none)');
  });
});
