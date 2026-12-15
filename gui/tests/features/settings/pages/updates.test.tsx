/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8): the updates section is driven through its
 * controller and view together. A history entry tied to a recorded step links to that step's row, and the row
 * says which version recorded it; an entry whose step is not listed has no link.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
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
