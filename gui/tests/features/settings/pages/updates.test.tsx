/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8): the updates section is driven through its
 * controller and view together. A history entry tied to a recorded step links to that step's row, and the row
 * says which version recorded it; an entry whose step is not listed has no link.
 */
import { render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DomainError, type RequestDiagnostics } from '../../../../src/client';
import type { AutoupdateStatusResult } from '../../../../src/client/generated/types';
import { connectContractMock } from '../../../../src/dev/contract-mock/index.ts';
import {
  UpdatesView,
  createDeviceApis,
  useUpdatesController,
  type DeviceApis,
  type HistoryEntry,
  type UpgradeStep,
} from '../../../../src/features/settings';

function diagnostics(method: string, dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics {
  return { method, requestId: null, status: null, dispatch, catalogDigest: 'd', attempts: 0, startedAt: 0, durationMs: 0 };
}

function status(overrides: Partial<AutoupdateStatusResult> = {}): AutoupdateStatusResult {
  return {
    active: false,
    autoUpgradeEnabled: true,
    installKind: 'script',
    track: 'nightly',
    supportedTracks: ['stable', 'nightly', 'internal'],
    environmentPathDigest: 'digest',
    lastExitCode: 0,
    lastRun: null,
    lastSkipReason: null,
    lastTrigger: null,
    lastTriggeredAt: null,
    nextRunAt: null,
    ok: true,
    pending: false,
    running: true,
    schedule: [{ hour: 4, minute: 5 }],
    trigger: 'daemon',
    ...overrides,
  };
}

const STEP: UpgradeStep = { id: 'mcp-entry-v1', key: 'mcp-entry', state: 'done', attempts: 1, updatedAt: null, hasDetail: false };

function Updates({ apis }: { readonly apis: DeviceApis }) {
  const { model, actions } = useUpdatesController(apis);
  return <UpdatesView model={model} actions={actions} />;
}

describe('updates section', () => {
  it('reads all three Contract Mock blocks', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'autoupdate.history': 'install-update-migration' } });
    const apis = createDeviceApis({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
    render(<Updates apis={apis} />);
    await waitFor(() => expect(within(screen.getByRole('region', { name: '自动更新' })).getByText('升级调度')).toBeInTheDocument());
    const history = await screen.findByRole('list', { name: '版本记录列表' });
    expect(within(history).getAllByRole('listitem').map((row) => row.textContent)).toEqual([
      expect.stringContaining('迁移'),
      expect.stringContaining('自动更新'),
      expect.stringContaining('首次安装'),
    ]);
    await waitFor(() => expect(within(screen.getByRole('region', { name: '迁移记录' })).getByText('旧启动配置文件数')).toBeInTheDocument());
  });

  it('shows the schedule and flags a scheduler error without claiming success', async () => {
    render(<Updates apis={{ autoupdate: vi.fn(async () => status({ lastError: 'boom' })) }} />);
    expect(await screen.findByText('04:05')).toBeInTheDocument();
    expect(screen.getByText('调度异常')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '迁移记录' })).toBeNull();
    expect(screen.queryByRole('region', { name: '版本记录' })).toBeNull();
  });

  it('drops a block whose port goes away with the new connection', async () => {
    const view = render(<Updates apis={{ autoupdate: vi.fn(async () => status()) }} />);
    expect(await screen.findByText('04:05')).toBeInTheDocument();
    view.rerender(<Updates apis={{}} />);
    await waitFor(() => expect(screen.queryByRole('region', { name: '自动更新' })).toBeNull());
    expect(screen.queryByText('04:05')).toBeNull();
  });

  it('says the status is not ready yet and reads again on 刷新', async () => {
    const autoupdate = vi.fn()
      .mockRejectedValueOnce(new DomainError('DAEMON_NOT_READY', 'x', null, diagnostics('autoupdate.status', 'not-dispatched')))
      .mockResolvedValueOnce(status());
    render(<Updates apis={{ autoupdate }} />);
    expect(await screen.findByText('升级状态还没准备好')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '刷新自动更新' }));
    expect(await screen.findByText('04:05')).toBeInTheDocument();
    expect(autoupdate).toHaveBeenCalledTimes(2);
  });

  it('links a history entry to its step row and names the version that recorded the step', async () => {
    const at = new Date(2026, 11, 8, 9, 30).getTime();
    const history: HistoryEntry[] = [
      { atMs: at, kind: 'migration', stepId: 'mcp-entry', version: '0.5.5.4' },
      { atMs: at, kind: 'migration', stepId: 'not-listed', version: '0.5.5.3' },
    ];
    const apis: DeviceApis = {
      steps: vi.fn(async () => ({ steps: [STEP], legacyFileCount: 0, legacyProcessCount: 2 })),
      history: vi.fn(async () => history),
    };
    render(<Updates apis={apis} />);
    const table = await screen.findByRole('table');
    const row = within(table).getByRole('row', { name: /旧启动参数迁移/ });
    expect(row).toHaveTextContent('记录为完成');
    expect(row).toHaveTextContent('0.5.5.4 · 12月8日');
    const list = await screen.findByRole('list', { name: '版本记录列表' });
    const [linked, unlinked] = within(list).getAllByRole('listitem');
    expect(within(unlinked!).queryByRole('button')).toBeNull();
    await userEvent.click(within(linked!).getByRole('button', { name: '查看迁移步骤' }));
    expect(row).toHaveFocus();
  });

  it('tells the step read failure apart from an empty history', async () => {
    const apis: DeviceApis = {
      steps: vi.fn(async () => { throw new Error('boom'); }),
      history: vi.fn(async () => []),
    };
    render(<Updates apis={apis} />);
    expect(await screen.findByText('迁移记录读取失败')).toBeInTheDocument();
    expect(await screen.findByText('还没有版本记录。')).toBeInTheDocument();
  });
});

describe('update preferences', () => {
  it('uses supported tracks and reloads each single-setting write before displaying it', async () => {
    window.Element.prototype.hasPointerCapture ??= () => false;
    window.Element.prototype.releasePointerCapture ??= () => {};
    window.Element.prototype.setPointerCapture ??= () => {};
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
    const original = status({ supportedTracks: ['nightly', 'stable'] });
    const disabled = { ...original, autoUpgradeEnabled: false };
    const switched = { ...disabled, track: 'stable' };
    const autoupdate = vi.fn().mockResolvedValueOnce(original).mockResolvedValueOnce(disabled).mockResolvedValueOnce(switched);
    const configureUpdate = vi.fn().mockResolvedValueOnce(disabled).mockResolvedValueOnce(switched);
    render(<Updates apis={{ autoupdate, configureUpdate }} />);
    const toggle = await screen.findByRole('switch', { name: '自动升级' });
    expect(toggle).toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => expect(screen.getByRole('switch')).not.toBeChecked());
    await userEvent.click(screen.getByRole('combobox', { name: '更新轨道' }));
    expect(screen.queryByRole('option', { name: /internal/i })).toBeNull();
    await userEvent.click(screen.getByRole('option', { name: /stable/i }));
    await waitFor(() => expect(screen.getByRole('combobox')).toHaveTextContent(/stable/i));
    expect(autoupdate).toHaveBeenCalledTimes(3);
    expect(configureUpdate.mock.calls).toEqual([[{ enabled: false }], [{ track: 'stable' }]]);
    expect(screen.getByText(/不会自动降级/)).toBeInTheDocument();
  });

  it('keeps developer installs and read-only catalogs read-only', async () => {
    const configureUpdate = vi.fn();
    const view = render(<Updates apis={{
      autoupdate: async () => status({ installKind: 'developer-index', track: null, supportedTracks: [], autoUpgradeEnabled: false }),
      configureUpdate,
    }} />);
    expect(await screen.findByText(/开发者安装/)).toBeInTheDocument();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('combobox')).toBeNull();
    view.rerender(<Updates apis={{ autoupdate: async () => status() }} />);
    expect(await screen.findByText(/nightly/i)).toBeInTheDocument();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(configureUpdate).not.toHaveBeenCalled();
  });

  it('locks both controls until an uncertain outcome is checked, without retrying', async () => {
    let rejectWrite!: (error: Error) => void;
    const configureUpdate = vi.fn(() => new Promise<never>((_, reject) => { rejectWrite = reject; }));
    const autoupdate = vi.fn(async () => status());
    render(<Updates apis={{ autoupdate, configureUpdate }} />);
    const toggle = await screen.findByRole('switch');
    await userEvent.click(toggle);
    expect(toggle).toBeDisabled();
    expect(toggle).toBeChecked();
    expect(screen.getByRole('combobox')).toBeDisabled();
    expect(screen.getByRole('button', { name: '刷新自动更新' })).toBeDisabled();
    rejectWrite(new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'x', null, diagnostics('autoupdate.configure', 'dispatched')));
    expect(await screen.findByText('保存结果未知')).toBeInTheDocument();
    expect(toggle).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '刷新自动更新' }));
    await waitFor(() => expect(screen.getByRole('switch')).toBeEnabled());
    expect(configureUpdate).toHaveBeenCalledTimes(1);
    expect(autoupdate).toHaveBeenCalledTimes(2);
  });

  it('shows a refusal without changing the switch and detects a stale readback', async () => {
    const configureUpdate = vi.fn()
      .mockRejectedValueOnce(new DomainError('CALLER_NOT_AUTHORIZED', 'private', null, diagnostics('autoupdate.configure', 'dispatched')))
      .mockResolvedValueOnce(status({ autoUpgradeEnabled: false }));
    render(<Updates apis={{ autoupdate: async () => status(), configureUpdate }} />);
    await userEvent.click(await screen.findByRole('switch'));
    expect(await screen.findByText('更新设置保存失败')).toBeInTheDocument();
    expect(screen.getByRole('switch')).toBeChecked();
    await userEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('保存结果未知')).toBeInTheDocument();
    expect(screen.getByRole('switch')).toBeChecked();
    expect(configureUpdate).toHaveBeenCalledTimes(2);
  });
});

it('requires refresh after the daemon acknowledges a change but the status read fails', async () => {
  const autoupdate = vi.fn().mockResolvedValueOnce(status()).mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(status({ autoUpgradeEnabled: false }));
  const configureUpdate = vi.fn().mockResolvedValue(status({ autoUpgradeEnabled: false }));
  render(<Updates apis={{ autoupdate, configureUpdate }} />);
  await userEvent.click(await screen.findByRole('switch'));
  expect(await screen.findByText('保存结果未知')).toBeInTheDocument();
  expect(screen.getByRole('switch')).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: '刷新自动更新' }));
  expect(await screen.findByRole('switch')).not.toBeChecked();
  expect(configureUpdate).toHaveBeenCalledTimes(1);
});

it('does not refresh an old connection when its write finishes after a rebind', async () => {
  let finish!: () => void;
  const configureUpdate = vi.fn(() => new Promise<never>((_, reject) => { finish = () => reject(new Error('late')); }));
  const autoupdate = vi.fn(async () => status());
  const view = render(<Updates apis={{ autoupdate, configureUpdate }} />);
  await userEvent.click(await screen.findByRole('switch'));
  view.rerender(<Updates apis={{ autoupdate: async () => status({ track: 'stable' }), configureUpdate: vi.fn() }} />);
  expect(await screen.findByRole('combobox')).toHaveTextContent('stable');
  finish();
  await waitFor(() => expect(screen.getByRole('switch')).toBeEnabled());
  expect(screen.queryByText('保存结果未知')).toBeNull();
  expect(autoupdate).toHaveBeenCalledTimes(1);
});

it('withholds the configure action when updates cannot be read back', () => {
  const configureUpdate = vi.fn();
  const { result } = renderHook(() => useUpdatesController({ configureUpdate }));
  expect(result.current.model.autoupdate).toBeNull();
  expect(result.current.actions.onConfigure).toBeUndefined();
  expect(configureUpdate).not.toHaveBeenCalled();
});
