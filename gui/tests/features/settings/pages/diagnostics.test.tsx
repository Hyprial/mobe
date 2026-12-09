/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8): the diagnostics section is driven through its
 * controller and view together. A block whose port is absent is not drawn; paging keeps the cursor stack and an
 * expired cursor asks for a fresh query instead of retrying by itself.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type RequestDiagnostics } from '../../../../src/client';
import type { LogPageResult } from '../../../../src/client/generated/types';
import { connectContractMock } from '../../../../src/dev/contract-mock/index.ts';
import {
  DiagnosticsView,
  createDeviceApis,
  useDiagnosticsController,
  type DeviceApis,
} from '../../../../src/features/settings';

function diagnostics(method: string, dispatch: RequestDiagnostics['dispatch']): RequestDiagnostics {
  return { method, requestId: null, status: null, dispatch, catalogDigest: 'd', attempts: 0, startedAt: 0, durationMs: 0 };
}

function page(overrides: Partial<LogPageResult> = {}): LogPageResult {
  return {
    entries: [{ component: 'daemon', event: 'daemon.started', level: 'info', timestamp: '2026-12-09T01:00:00Z' }],
    nextCursor: null,
    order: 'file-offset',
    partial: false,
    partialReasons: [],
    skippedLines: 0,
    snapshotExpiresInSeconds: 60,
    ...overrides,
  };
}

function Diagnostics({ apis }: { readonly apis: DeviceApis }) {
  const { model, actions } = useDiagnosticsController(apis);
  return <DiagnosticsView model={model} actions={actions} />;
}

describe('diagnostics section', () => {
  it('reads the Contract Mock snapshot and log page', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const apis = createDeviceApis({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
    render(<Diagnostics apis={apis} />);
    const snapshot = screen.getByRole('region', { name: '运行快照' });
    await waitFor(() => expect(within(snapshot).getByText('Agent 观测条目')).toBeInTheDocument());
    expect(within(snapshot).getByText('滞留收件人条目')).toBeInTheDocument();
    const table = await screen.findByRole('region', { name: '日志记录' });
    expect(within(table).getAllByRole('row')).toHaveLength(2);
  });

  it('draws only the blocks whose ports exist', async () => {
    render(<Diagnostics apis={{ diagnostic: vi.fn(async () => ({ observedAtMs: null, actorCount: 2, strandedCount: 1 })) }} />);
    expect(await screen.findByText('2')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '日志事件摘要' })).toBeNull();
  });

  it('labels the log rows and says why a page is partial', async () => {
    const logs = vi.fn(async () => page({
      entries: [{ component: 'worker', event: 'worker.exited', level: 'error', timestamp: '2026-12-09T01:00:00Z' }],
      partial: true,
      partialReasons: ['logs-unavailable'],
      skippedLines: 3,
    }));
    render(<Diagnostics apis={{ logs }} />);
    const table = await screen.findByRole('region', { name: '日志记录' });
    expect(within(table).getAllByRole('row')[1]).toHaveTextContent(/错误\s*Worker\s*Worker 退出/);
    expect(screen.getByText('找不到日志目录。本页跳过 3 条记录。')).toBeInTheDocument();
  });

  it('pages forward with the cursor and back by popping it', async () => {
    const logs = vi.fn(async (cursor?: string) => (cursor === 'c2' ? page({ nextCursor: null }) : page({ nextCursor: 'c2' })));
    render(<Diagnostics apis={{ logs }} />);
    await userEvent.click(await screen.findByRole('button', { name: '下一页' }));
    expect(await screen.findByText('第 2 页')).toBeInTheDocument();
    expect(logs).toHaveBeenLastCalledWith('c2', expect.any(AbortSignal));
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '上一页' }));
    expect(await screen.findByText('第 1 页')).toBeInTheDocument();
    expect(logs).toHaveBeenLastCalledWith(undefined, expect.any(AbortSignal));
    expect(logs).toHaveBeenCalledTimes(3);
  });

  it('asks for a fresh query when the cursor expired and does not retry by itself', async () => {
    const logs = vi.fn()
      .mockResolvedValueOnce(page({ nextCursor: 'c2' }))
      .mockRejectedValueOnce(new DomainError('LOG_CURSOR_INVALID', 'x', null, diagnostics('logs.tail', 'dispatched')));
    render(<Diagnostics apis={{ logs }} />);
    await userEvent.click(await screen.findByRole('button', { name: '下一页' }));
    expect(await screen.findByText('日志快照已失效')).toBeInTheDocument();
    expect(logs).toHaveBeenCalledTimes(2);
  });

  it('tells an unknown snapshot outcome apart from a failure and reads again on 刷新', async () => {
    const diagnostic = vi.fn()
      .mockRejectedValueOnce(new TransportError('network', 'NETWORK', 'x', diagnostics('diagnostic.snapshot', 'unknown')))
      .mockRejectedValueOnce(new Error('boom'));
    render(<Diagnostics apis={{ diagnostic }} />);
    expect(await screen.findByText('运行诊断结果未知')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '刷新运行快照' }));
    expect(await screen.findByText('运行诊断查询失败')).toBeInTheDocument();
    expect(diagnostic).toHaveBeenCalledTimes(2);
  });

  it('drops a block whose port goes away with the new connection', async () => {
    const view = render(<Diagnostics apis={{
      diagnostic: vi.fn(async () => ({ observedAtMs: null, actorCount: 2, strandedCount: 1 })),
      logs: vi.fn(async () => page()),
    }} />);
    expect(await screen.findByText('2')).toBeInTheDocument();
    expect(await screen.findByRole('region', { name: '日志记录' })).toBeInTheDocument();
    view.rerender(<Diagnostics apis={{}} />);
    await waitFor(() => expect(screen.queryByRole('region', { name: '运行快照' })).toBeNull());
    expect(screen.queryByRole('region', { name: '日志记录' })).toBeNull();
  });
});
