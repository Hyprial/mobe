/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8): the updates section is driven through its
 * controller and view together. A history entry tied to a recorded step links to that step's row, and the row
 * says which version recorded it; an entry whose step is not listed has no link.
 */
import { render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { DomainError, type RequestDiagnostics } from '../../../../src/client';
import type { AutoupdateStatusResult } from '../../../../src/client/generated/types';
import { connectContractMock, contractExamples } from '../../../../src/dev/contract-mock/index.ts';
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

function contractStatus(overrides: Partial<AutoupdateStatusResult> = {}): AutoupdateStatusResult {
  const example = contractExamples('autoupdate.status').find((entry) => entry.kind === 'success');
  if (!example || !('result' in example)) throw new Error('missing autoupdate.status contract example');
  return { ...(structuredClone(example.result) as unknown as AutoupdateStatusResult), ...overrides };
}

function status(overrides: Partial<AutoupdateStatusResult> = {}): AutoupdateStatusResult {
  return contractStatus({
    lastExitCode: 0,
    nextRunAt: null,
    schedule: [{ hour: 4, minute: 5 }],
    ...overrides,
  });
}

const STEP: UpgradeStep = { id: 'mcp-entry-v1', key: 'mcp-entry', state: 'done', attempts: 1, updatedAt: null, hasDetail: false };

function Updates({ apis, application = false }: { readonly apis: DeviceApis; readonly application?: boolean }) {
  const { model, actions } = useUpdatesController(apis);
  return <UpdatesView model={model} actions={actions} application={application} />;
}

describe('explicit update check', () => {
  const current = { currentVersion: '2.0', availableVersion: '2.0', track: 'nightly', availableDecision: 'current' };
  const base = {
    status: vi.fn().mockResolvedValue({ version: '2.0', running: true, phase: 'serving' }),
    autoupdate: vi.fn().mockResolvedValue(status()),
  };

  it('keeps checks independent of writes and clears old results on failure and recovery', async () => {
    const checkUpdate = vi.fn().mockResolvedValueOnce(current).mockRejectedValueOnce(new Error('private'))
      .mockResolvedValueOnce({ ...current, availableVersion: '1.9', availableDecision: 'downgrade' });
    render(<Updates application apis={{ ...base, checkUpdate }} />);
    const button = await screen.findByRole('button', { name: '检查更新' });
    expect(checkUpdate).not.toHaveBeenCalled();
    expect(screen.queryByRole('switch')).toBeNull();
    await userEvent.click(button);
    expect(await screen.findByText('已是最新版本')).toBeInTheDocument();
    await userEvent.click(button);
    expect(await screen.findByText('检查更新失败')).toBeInTheDocument();
    expect(screen.queryByText('已是最新版本')).toBeNull();
    expect(screen.queryByText(/private/)).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '重新检查' }));
    expect(await screen.findByText(/当前版本高于所选轨道/)).toBeInTheDocument();
    expect(screen.queryByText('检查更新失败')).toBeNull();
    expect(checkUpdate).toHaveBeenCalledTimes(3);
  });

  it('offers the published update on the matching device in Contract Mock', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'autoupdate.check': 'upgrade' } });
    const apis = createDeviceApis({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
    render(<Updates application apis={apis} />);
    await userEvent.click(await screen.findByRole('button', { name: '检查更新' }));
    expect(await screen.findByText(/有可用更新.*稍后再查/)).toBeInTheDocument();
  });

  it('waits for the running version to be confirmed before offering a check', async () => {
    let confirm!: () => void;
    const checkUpdate = vi.fn().mockResolvedValue(current);
    const running = vi.fn(() => new Promise<{ version: string; running: true; phase: 'serving' }>(resolve => {
      confirm = () => resolve({ version: '2.0', running: true, phase: 'serving' });
    }));
    render(<Updates application apis={{ ...base, status: running, checkUpdate }} />);
    await screen.findByText('04:05');
    expect(screen.queryByRole('button', { name: '检查更新' })).toBeNull();
    confirm();
    await userEvent.click(await screen.findByRole('button', { name: '检查更新' }));
    expect(await screen.findByText('已是最新版本')).toBeInTheDocument();
  });

  it('does not report success when a different version is running', async () => {
    const checkUpdate = vi.fn().mockResolvedValue({ ...current, currentVersion: '2.1', availableVersion: '2.1' });
    render(<Updates application apis={{ ...base, checkUpdate }} />);
    await userEvent.click(await screen.findByRole('button', { name: '检查更新' }));
    expect(await screen.findByText(/重新打开/)).toBeInTheDocument();
    expect(screen.queryByText('已是最新版本')).toBeNull();
  });

  it('cancels the pending read on refresh and rejects a stale response', async () => {
    let finish!: (value: typeof current) => void;
    const checkUpdate = vi.fn().mockReturnValue(new Promise<typeof current>(resolve => { finish = resolve; }));
    render(<Updates application apis={{ ...base, checkUpdate }} />);
    const button = await screen.findByRole('button', { name: '检查更新' });
    await userEvent.click(button);
    expect(button).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '刷新自动更新' }));
    expect(checkUpdate.mock.calls[0]![0].aborted).toBe(true);
    finish(current);
    expect(await screen.findByRole('button', { name: '检查更新' })).toBeEnabled();
    expect(screen.queryByText('已是最新版本')).toBeNull();
  });

  it('hides checks in device diagnostics and developer installs', async () => {
    const checkUpdate = vi.fn();
    const view = render(<Updates apis={{ ...base, checkUpdate }} />);
    await screen.findByText('04:05');
    expect(screen.queryByRole('button', { name: '检查更新' })).toBeNull();
    const autoupdate = async () => status({ installKind: 'developer-index', track: null, supportedTracks: [] });
    view.rerender(<Updates application apis={{ ...base, checkUpdate, autoupdate }} />);
    await screen.findByText(/开发者安装/);
    expect(screen.queryByRole('button', { name: '检查更新' })).toBeNull();
    expect(checkUpdate).not.toHaveBeenCalled();
  });

  it('cancels the pending check when leaving settings and never resumes it on return', async () => {
    const checkUpdate = vi.fn().mockReturnValue(new Promise(() => {}));
    const apis = { ...base, checkUpdate };
    const view = render(<Updates application apis={apis} />);
    await userEvent.click(await screen.findByRole('button', { name: '检查更新' }));
    view.unmount();
    expect(checkUpdate.mock.calls[0]![0].aborted).toBe(true);
    render(<Updates application apis={apis} />);
    expect(await screen.findByRole('button', { name: '检查更新' })).toBeEnabled();
    expect(checkUpdate).toHaveBeenCalledTimes(1);
  });
});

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
  beforeAll(() => {
    window.Element.prototype.hasPointerCapture ??= () => false;
    window.Element.prototype.releasePointerCapture ??= () => {};
    window.Element.prototype.setPointerCapture ??= () => {};
    window.HTMLElement.prototype.scrollIntoView ??= () => {};
  });

  it('uses supported tracks and reloads each single-setting write before displaying it', async () => {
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

  it('keeps the confirmed track during recovery until the user explicitly selects it again', async () => {
    const user = userEvent.setup();
    const original = status({ track: 'nightly' });
    const switched = status({ track: 'stable' });
    let current = original;
    const autoupdate = vi.fn(async () => current);
    const configureUpdate = vi.fn()
      .mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'private/.recovery-pending', null,
        diagnostics('autoupdate.configure', 'dispatched')))
      .mockImplementationOnce(async () => { current = switched; return current; });
    const apis = { autoupdate, configureUpdate };
    const view = render(<Updates application apis={apis} />);
    const select = await screen.findByRole('combobox', { name: '更新轨道' });
    const chooseStable = async () => {
      await user.click(select);
      await user.click(await screen.findByRole('option', { name: 'stable' }));
    };
    await chooseStable();
    const hint = /请先从本机原入口打开 mobe 完成恢复，再重新选择轨道/;
    expect(await screen.findByText(hint)).toBeInTheDocument();
    expect(screen.queryByText(/private|recovery-pending|已保存|保存结果未知/)).toBeNull();
    expect(select).toHaveTextContent('nightly');
    expect(screen.getByRole('switch')).toBeChecked();
    expect(configureUpdate).toHaveBeenCalledTimes(1);
    await chooseStable();
    await waitFor(() => expect(select).toHaveTextContent('stable'));
    expect(screen.queryByText(hint)).toBeNull();
    expect(configureUpdate.mock.calls).toEqual([[{ track: 'stable' }], [{ track: 'stable' }]]);
    expect(autoupdate).toHaveBeenCalledTimes(2);
    view.unmount();
    render(<Updates application apis={apis} />);
    expect(await screen.findByRole('combobox')).toHaveTextContent('stable');
    expect(configureUpdate).toHaveBeenCalledTimes(2);
  });

  it('does not give track recovery instructions when the automatic upgrade switch fails', async () => {
    const configureUpdate = vi.fn().mockRejectedValue(new DomainError('SERVICE_UNAVAILABLE', 'private', null,
      diagnostics('autoupdate.configure', 'dispatched')));
    render(<Updates application apis={{ autoupdate: async () => status(), configureUpdate }} />);
    await userEvent.click(await screen.findByRole('switch'));
    expect(await screen.findByText('更新设置保存失败')).toBeInTheDocument();
    expect(screen.queryByText(/完成恢复|重新选择轨道|private/)).toBeNull();
    expect(screen.getByRole('switch')).toBeChecked();
    expect(configureUpdate.mock.calls).toEqual([[{ enabled: false }]]);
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

describe('automatic upgrade failure warning', () => {
  const RETRY_ISO = '2026-12-22T04:20:00+00:00';
  const NEXT_ISO = '2026-12-23T03:00:00+00:00';
  const RAW_ERROR = 'download failed at https://dl.hyprial.com/wheel/internal/mobe.whl into /var/tmp/mobe-upgrade-secret';

  it.each([
    ['UPGRADE_CHECK_FAILED', '无法检查或下载新版本，可能是网络不通。'],
    ['UPGRADE_FAILED', '安装没有完成，可能是下载太慢或中断。'],
    ['UPGRADE_INTERRUPTED', '升级中途被中断。'],
  ])('explains %s with retryAt and reassures that the current version still works', async (code, reason) => {
    const formattedRetry = new Date(RETRY_ISO).toLocaleString();
    const formattedNext = new Date(NEXT_ISO).toLocaleString();
    render(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            nextRunAt: NEXT_ISO,
            retryAt: RETRY_ISO,
            lastRun: { ok: false, code, error: RAW_ERROR },
          })),
        }}
      />,
    );
    const region = screen.getByRole('region', { name: '自动更新' });
    expect(await within(region).findByText('上次自动升级没有成功')).toBeInTheDocument();
    const expectedText = `${reason}将在 ${formattedRetry} 再试一次。当前版本可以继续使用。`;
    expect(within(region).getByText(expectedText)).toBeInTheDocument();
    expect(expectedText).not.toContain(formattedNext);
    expect(region.textContent).not.toContain(RAW_ERROR);
    expect(region.textContent).not.toContain('https://dl.hyprial.com');
    expect(region.textContent).not.toContain('/var/tmp/mobe-upgrade-secret');
    expect(region.textContent).not.toContain(code);
  });

  it('uses the daily schedule wording when retryAt is null', async () => {
    render(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            nextRunAt: NEXT_ISO,
            retryAt: null,
            lastRun: { ok: false, code: 'UPGRADE_FAILED', error: RAW_ERROR },
          })),
        }}
      />,
    );
    const region = screen.getByRole('region', { name: '自动更新' });
    expect(await within(region).findByText('上次自动升级没有成功')).toBeInTheDocument();
    expect(
      within(region).getByText('安装没有完成，可能是下载太慢或中断。下次按每日计划再试。当前版本可以继续使用。'),
    ).toBeInTheDocument();
    expect(region.textContent).not.toContain(RAW_ERROR);
    expect(region.textContent).not.toContain('UPGRADE_FAILED');
  });

  it.each([
    ['unknown code', { ok: false, code: 'UPGRADE_ROLLBACK_BROKEN', error: RAW_ERROR }],
    ['missing code', { ok: false, error: RAW_ERROR }],
  ])('uses generic guidance without claiming the current version works for %s', async (_label, lastRun) => {
    render(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            retryAt: null,
            lastRun,
          })),
        }}
      />,
    );
    const region = screen.getByRole('region', { name: '自动更新' });
    expect(await within(region).findByText('上次自动升级没有成功')).toBeInTheDocument();
    expect(
      within(region).getByText('升级没有完成。请运行 mobe doctor 查看原因。下次按每日计划再试。'),
    ).toBeInTheDocument();
    expect(region.textContent).not.toContain('当前版本可以继续使用');
    expect(region.textContent).not.toContain(RAW_ERROR);
    expect(region.textContent).not.toContain('UPGRADE_ROLLBACK_BROKEN');
  });

  it('omits both retry sentences when automatic upgrades are switched off', async () => {
    const view = render(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            autoUpgradeEnabled: false,
            retryAt: RETRY_ISO,
            lastRun: { ok: false, code: 'UPGRADE_CHECK_FAILED', error: RAW_ERROR },
          })),
        }}
      />,
    );
    const region = screen.getByRole('region', { name: '自动更新' });
    expect(await within(region).findByText('上次自动升级没有成功')).toBeInTheDocument();
    expect(
      within(region).getByText('无法检查或下载新版本，可能是网络不通。当前版本可以继续使用。'),
    ).toBeInTheDocument();
    expect(region.textContent).not.toContain('再试');

    view.rerender(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            autoUpgradeEnabled: false,
            retryAt: null,
            lastRun: { ok: false, code: 'OTHER_CODE', error: RAW_ERROR },
          })),
        }}
      />,
    );
    expect(await within(region).findByText('升级没有完成。请运行 mobe doctor 查看原因。')).toBeInTheDocument();
    expect(region.textContent).not.toContain('再试');
    expect(region.textContent).not.toContain('当前版本可以继续使用');
  });

  it.each([
    ['succeeded', contractStatus({ lastRun: { ok: true, upgraded: false } })],
    ['skipped run', contractStatus({ lastSkipReason: 'disabled', lastRun: { ok: true, skipped: true } })],
    ['skipped without run', contractStatus({ lastSkipReason: 'disabled', lastRun: null })],
  ])('shows no warning when the last run %s', async (_label, payload) => {
    render(<Updates apis={{ autoupdate: vi.fn(async () => payload) }} />);
    const region = screen.getByRole('region', { name: '自动更新' });
    await within(region).findByText('升级调度');
    expect(within(region).queryByText('上次自动升级没有成功')).toBeNull();
    expect(within(region).queryByText('调度异常')).toBeNull();
  });

  it('gives scheduler lastError priority over lastRun failure', async () => {
    render(
      <Updates
        apis={{
          autoupdate: vi.fn(async () => contractStatus({
            lastError: 'scheduler boom',
            retryAt: RETRY_ISO,
            lastRun: { ok: false, code: 'UPGRADE_FAILED', error: RAW_ERROR },
          })),
        }}
      />,
    );
    const region = screen.getByRole('region', { name: '自动更新' });
    expect(await within(region).findByText('调度异常')).toBeInTheDocument();
    expect(within(region).queryByText('上次自动升级没有成功')).toBeNull();
    expect(region.textContent).not.toContain(RAW_ERROR);
    expect(region.textContent).not.toContain('scheduler boom');
  });
});
