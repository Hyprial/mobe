/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.5, §2.1a, §3.1): the device page is driven
 * through its controller and view together, over the same notification provider and toast host the shell mounts.
 * - This machine shows daemon.status, agent.list and the section links; a remote device shows what the device
 *   list says and rows reading 「到该设备上管理」.
 * - 「重启 daemon」 exists only with both the restart port and the shell's beginTransition, always asks first,
 *   and sends one request per confirmation; an unknown outcome is said and not resent.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type RequestDiagnostics } from '../../../../src/client';
import { unavailableNotice } from '../../../../src/components/notifications';
import {
  DevicePageView,
  useDevicePageController,
  type DeviceApis,
  type DeviceRecord,
  type DeviceSectionLink,
} from '../../../../src/features/settings';
import { renderWithNotifications } from '../../../support/notify-harness';

const ALL_SECTIONS: Record<DeviceSectionLink, boolean> = { 'provider-keys': true, platforms: true, diagnostics: true, updates: true };

function diagnostics(method: string, dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics {
  return { method, requestId: null, status: null, dispatch, catalogDigest: 'd', attempts: 0, startedAt: 0, durationMs: 0 };
}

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

function localApis(extra: Partial<DeviceApis> = {}): DeviceApis {
  return {
    devices: vi.fn(async () => [
      record({ deviceId: 'dev-a', name: 'desk', current: true, platform: 'macos' }),
      record({ deviceId: 'dev-b', name: 'laptop', presence: 'offline', lastSeenAtMs: null, agentCount: 4 }),
    ]),
    status: vi.fn(async () => ({ phase: 'reconciled' as const, running: true as const, version: '2.0.0' })),
    agents: vi.fn(async () => [{ agentId: 'w', name: 'worker', running: true }, { agentId: 'r', name: 'reviewer', running: false }]),
    ...extra,
  };
}

interface PageProps {
  readonly apis: DeviceApis;
  readonly deviceId?: string | null;
  readonly sections?: Record<DeviceSectionLink, boolean>;
  readonly beginTransition?: () => void;
  readonly onOpenSection?: (section: DeviceSectionLink) => void;
  readonly onOpenAgent?: (agentId: string) => void;
  readonly onBackToDevices?: () => void;
}

function Page(props: PageProps) {
  const { model, actions } = useDevicePageController({
    apis: props.apis,
    deviceId: props.deviceId ?? null,
    sections: props.sections ?? ALL_SECTIONS,
    ...(props.beginTransition ? { beginTransition: props.beginTransition } : {}),
    onOpenSection: props.onOpenSection ?? vi.fn(),
    onOpenAgent: props.onOpenAgent ?? vi.fn(),
    onBackToDevices: props.onBackToDevices ?? vi.fn(),
  });
  return (
    <>
      <h1>{model.title}</h1>
      <DevicePageView model={model} actions={actions} />
    </>
  );
}

async function confirmRestart(): Promise<void> {
  await userEvent.click(await screen.findByRole('button', { name: '重启 daemon' }));
  const dialog = await screen.findByRole('dialog');
  await userEvent.click(within(dialog).getByRole('button', { name: '重启' }));
}

function toastTexts(): string[] {
  return [...document.querySelectorAll('.toast-host .toast-text')].map((node) => node.textContent ?? '');
}

describe('device page for this machine', () => {
  it('shows the daemon, the agents and the section links', async () => {
    const onOpenSection = vi.fn();
    const onOpenAgent = vi.fn();
    renderWithNotifications(<Page apis={localApis()} onOpenSection={onOpenSection} onOpenAgent={onOpenAgent} />);
    expect(await screen.findByText('运行中 · 恢复完成')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('desk');
    expect(screen.getByText('macOS')).toBeInTheDocument();
    expect(screen.getByText('2.0.0')).toBeInTheDocument();
    const agents = await screen.findByRole('list', { name: 'Agent 列表' });
    expect(within(agents).getAllByRole('listitem').map((row) => row.textContent)).toEqual(['worker运行中', 'reviewer未运行']);
    await userEvent.click(within(agents).getByRole('button', { name: /reviewer/ }));
    expect(onOpenAgent).toHaveBeenCalledWith('r');
    await userEvent.click(screen.getByRole('button', { name: '运行诊断' }));
    expect(onOpenSection).toHaveBeenCalledWith('diagnostics');
    expect(screen.queryByText('到该设备上管理')).toBeNull();
  });

  it('puts every block heading in the block header row', async () => {
    const { container } = renderWithNotifications(<Page apis={localApis()} />);
    await screen.findByRole('list', { name: 'Agent 列表' });
    const headings = [...container.querySelectorAll('.device-block h2')];
    expect(headings.map((heading) => heading.textContent)).toEqual(['状态', 'Agent']);
    expect(headings.filter((heading) => !heading.parentElement?.classList.contains('device-block__header'))).toEqual([]);
  });

  it('lists only the sections whose ports exist', async () => {
    const sections = { 'provider-keys': false, platforms: true, diagnostics: false, updates: true };
    renderWithNotifications(<Page apis={localApis()} sections={sections} />);
    await screen.findByText('运行中 · 恢复完成');
    const block = screen.getByRole('region', { name: '管理' });
    expect(within(block).getAllByRole('button').map((button) => button.textContent)).toEqual(['平台接入', '服务更新与迁移记录']);
  });

  it('says it waits for the network and does not ask for a restart', async () => {
    const status = vi.fn(async () => ({ network: 'waiting' as const, phase: 'reconciled' as const, running: true as const, version: '2.0.0' }));
    renderWithNotifications(<Page apis={localApis({ status })} />);
    expect(await screen.findByText('运行中 · 正在等网络')).toBeInTheDocument();
    expect(screen.queryByText(/重启/)).toBeNull();
  });

  it('says the network needs a login or the clock is wrong', async () => {
    const status = vi.fn(async () => ({ network: 'untrusted' as const, phase: 'reconciled' as const, running: true as const, version: '2.0.0' }));
    renderWithNotifications(<Page apis={localApis({ status })} />);
    expect(await screen.findByText('运行中 · 网络需要登录，或本机时间不准')).toBeInTheDocument();
    expect(screen.queryByText(/重启/)).toBeNull();
  });

  it('says the daemon is restoring without claiming it stopped', async () => {
    const status = vi.fn(async () => { throw new DomainError('DAEMON_RESTORING', 'x', null, diagnostics('daemon.status', 'not-dispatched')); });
    renderWithNotifications(<Page apis={localApis({ status })} />);
    expect(await screen.findByText('服务正在恢复，这次没有查询状态。请稍后手动刷新。')).toBeInTheDocument();
    expect(screen.getByText('状态未确认')).toBeInTheDocument();
  });

  it('says the agent list failed instead of inventing names', async () => {
    const agents = vi.fn(async () => { throw new Error('down'); });
    renderWithNotifications(<Page apis={localApis({ agents })} />);
    expect(await screen.findByText('Agent 列表读取失败，可点「刷新」重试。')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Agent 列表' })).toBeNull();
  });
});

describe('restarting the daemon', () => {
  it('has no restart control without the port or without beginTransition', async () => {
    const { unmount } = renderWithNotifications(<Page apis={localApis()} beginTransition={vi.fn()} />);
    await screen.findByText('运行中 · 恢复完成');
    expect(screen.queryByRole('button', { name: '重启 daemon' })).toBeNull();
    unmount();
    renderWithNotifications(<Page apis={localApis({ restart: vi.fn() })} />);
    await screen.findByText('运行中 · 恢复完成');
    expect(screen.queryByRole('button', { name: '重启 daemon' })).toBeNull();
  });

  it('asks first, sends once, then hands over to the transition', async () => {
    const restart = vi.fn(async () => ({ operationId: 'op-1', replayed: false }));
    const beginTransition = vi.fn();
    renderWithNotifications(<Page apis={localApis({ restart })} beginTransition={beginTransition} />);
    await userEvent.click(await screen.findByRole('button', { name: '重启 daemon' }));
    expect(restart).not.toHaveBeenCalled();
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(restart).not.toHaveBeenCalled();
    await confirmRestart();
    await waitFor(() => expect(beginTransition).toHaveBeenCalledTimes(1));
    expect(restart).toHaveBeenCalledTimes(1);
    expect(toastTexts()).toEqual(['已请求重启 daemon，正在重新连接。']);
  });

  it('says an unknown outcome once and does not resend or transition', async () => {
    const restart = vi.fn(async () => { throw new TransportError('network', 'NETWORK', 'x', diagnostics('daemon.restart', 'unknown')); });
    const beginTransition = vi.fn();
    renderWithNotifications(<Page apis={localApis({ restart })} beginTransition={beginTransition} />);
    await confirmRestart();
    await waitFor(() => expect(toastTexts()).toEqual(['重启结果未知，请稍后刷新核对；不会再次发送。']));
    expect(restart).toHaveBeenCalledTimes(1);
    expect(beginTransition).not.toHaveBeenCalled();
  });

  it('routes a catalog refusal through the unavailable notice and keeps the control', async () => {
    const restart = vi.fn(async () => {
      throw new TransportError('configuration', 'METHOD_NOT_FOUND', 'x', diagnostics('daemon.restart', 'not-dispatched'));
    });
    renderWithNotifications(<Page apis={localApis({ restart })} beginTransition={vi.fn()} />);
    await confirmRestart();
    await waitFor(() => expect(toastTexts()).toEqual([unavailableNotice('重启 daemon').text]));
    expect(screen.getByRole('button', { name: '重启 daemon' })).toBeEnabled();
  });

  it('reports any other failure with its code', async () => {
    const restart = vi.fn(async () => { throw new DomainError('DAEMON_BUSY', 'x', null, diagnostics('daemon.restart', 'dispatched')); });
    renderWithNotifications(<Page apis={localApis({ restart })} beginTransition={vi.fn()} />);
    await confirmRestart();
    await waitFor(() => expect(toastTexts()).toEqual(['重启没有完成（DAEMON_BUSY）。']));
  });
});

describe('device page for another device', () => {
  it('shows the offline banner, the agent count and rows to manage on that device', async () => {
    const apis = localApis({ restart: vi.fn() });
    renderWithNotifications(<Page apis={apis} deviceId="dev-b" beginTransition={vi.fn()} />);
    expect(await screen.findByText('设备离线：还没有上次在线的记录。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('laptop');
    expect(screen.getByText('4 个 Agent')).toBeInTheDocument();
    const block = screen.getByRole('region', { name: '管理' });
    expect(within(block).getAllByText('到该设备上管理')).toHaveLength(4);
    expect(within(block).queryAllByRole('button')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: '重启 daemon' })).toBeNull();
    expect(screen.queryByText('运行中 · 恢复完成')).toBeNull();
  });

  it('says the device is missing and goes back to the list', async () => {
    const onBackToDevices = vi.fn();
    renderWithNotifications(<Page apis={localApis()} deviceId="dev-gone" onBackToDevices={onBackToDevices} />);
    await userEvent.click(await screen.findByRole('button', { name: '返回设备列表' }));
    expect(onBackToDevices).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('找不到这台设备');
  });
});
