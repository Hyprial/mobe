/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.8): the diagnostics section is driven through its
 * controller and view together. A block whose port is absent is not drawn; paging keeps the cursor stack and an
 * expired cursor asks for a fresh query instead of retrying by itself.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DomainError, TransportError, type RequestDiagnostics } from '../../../../src/client';
import type { DaemonStatusResult, LogPageResult } from '../../../../src/client/generated/types';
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
    expect(await screen.findByText(/^运行中/)).toBeInTheDocument();
    const snapshot = screen.getByRole('region', { name: '运行快照' });
    await waitFor(() => expect(within(snapshot).getByText('Agent 观测条目')).toBeInTheDocument());
    expect(within(snapshot).getByText('滞留收件人条目')).toBeInTheDocument();
    const table = await screen.findByRole('region', { name: '日志记录' });
    expect(within(table).getAllByRole('row')).toHaveLength(2);
  });

  it('draws only the blocks whose ports exist', async () => {
    render(<Diagnostics apis={{ diagnostic: vi.fn(async () => ({ observedAtMs: null, actorCount: 2, strandedCount: 1 })) }} />);
    expect(await screen.findByText('2')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '本机服务' })).toBeNull();
    expect(screen.queryByRole('region', { name: '日志事件摘要' })).toBeNull();
  });

  it.each([
    ['waiting', '正在等网络', '检查网络'],
    ['untrusted', '网络需要登录，或本机时间不准', '校准时间'],
  ] as const)('explains %s and clears the warning on a fresh service read', async (network, label, nextStep) => {
    const running = { running: true, phase: 'reconciled', version: '2.0.0' } as const;
    const status = vi.fn<NonNullable<DeviceApis['status']>>()
      .mockResolvedValueOnce({ ...running, network })
      .mockResolvedValueOnce(running);
    const diagnostic = vi.fn(async () => ({ observedAtMs: null, actorCount: 1, strandedCount: 0 }));
    render(<Diagnostics apis={{ status, diagnostic }} />);
    const service = screen.getByRole('region', { name: '本机服务' });
    await waitFor(() => expect(service).toHaveTextContent(label));
    expect(service).toHaveTextContent(nextStep);
    expect(service).not.toHaveTextContent(/账号失效|重新登录|模型可用/);
    await userEvent.click(within(service).getByRole('button', { name: '刷新本机服务状态' }));
    await waitFor(() => expect(service).toHaveTextContent('运行中 · 恢复完成'));
    expect(service).not.toHaveTextContent(nextStep);
    expect(status).toHaveBeenCalledTimes(2);
    expect(diagnostic).toHaveBeenCalledTimes(1);
  });

  it('keeps a timeout distinct from offline and login expiry even with a successful snapshot', async () => {
    const status = vi.fn()
      .mockRejectedValueOnce(new TransportError('timeout', 'REQUEST_TIMEOUT', 'private', diagnostics('daemon.status', 'unknown')))
      .mockRejectedValueOnce(new Error('private'));
    render(<Diagnostics apis={{ status, diagnostic: async () => ({ observedAtMs: null, actorCount: 1, strandedCount: 0 }) }} />);
    expect(await screen.findByText('Agent 观测条目')).toBeInTheDocument();
    const service = screen.getByRole('region', { name: '本机服务' });
    expect(service).toHaveTextContent('查询结果未知');
    expect(service).toHaveTextContent('重新打开');
    expect(service).not.toHaveTextContent(/等网络|离线|重新登录|private/);
    await userEvent.click(within(service).getByRole('button', { name: '刷新本机服务状态' }));
    await waitFor(() => expect(service).toHaveTextContent('未能读取服务状态'));
    expect(service).not.toHaveTextContent(/等网络|离线|重新登录|private/);
  });

  it.each([
    ['DAEMON_RESTORING', '服务正在恢复'],
    ['HTTP_NOT_READY', '服务状态查询还没准备好'],
  ])('preserves %s without guessing a network or login issue', async (code, message) => {
    const status = vi.fn().mockRejectedValue(new DomainError(code, 'private', null, diagnostics('daemon.status', 'not-dispatched')));
    render(<Diagnostics apis={{ status }} />);
    const service = screen.getByRole('region', { name: '本机服务' });
    await waitFor(() => expect(service).toHaveTextContent(message));
    expect(service).not.toHaveTextContent(/等网络|网络需要登录|离线|重新登录|查询结果未知|private/);
    expect(within(service).getByRole('button', { name: '刷新本机服务状态' })).toBeEnabled();
    expect(status).toHaveBeenCalledTimes(1);
  });

  it('cancels a pending status read when the port disappears and ignores its late answer', async () => {
    let resolve!: (value: DaemonStatusResult) => void;
    const pending = new Promise<DaemonStatusResult>((done) => { resolve = done; });
    const status = vi.fn<NonNullable<DeviceApis['status']>>(() => pending);
    const view = render(<Diagnostics apis={{ status }} />);
    expect(screen.getByRole('button', { name: '刷新本机服务状态' })).toBeDisabled();
    view.rerender(<Diagnostics apis={{}} />);
    expect(status.mock.calls[0]?.[0]?.aborted).toBe(true);
    await act(async () => resolve({ running: true, phase: 'serving', version: '2.0.0', network: 'waiting' }));
    expect(screen.queryByRole('region', { name: '本机服务' })).toBeNull();
  });

  it('clears the previous network warning while the refresh is pending', async () => {
    const running = { running: true, phase: 'reconciled', version: '2.0.0' } as const;
    let finish!: (status: DaemonStatusResult) => void;
    const pending = new Promise<DaemonStatusResult>((resolve) => { finish = resolve; });
    const status = vi.fn<NonNullable<DeviceApis['status']>>()
      .mockResolvedValueOnce({ ...running, network: 'waiting' })
      .mockReturnValueOnce(pending);
    render(<Diagnostics apis={{ status }} />);
    const service = screen.getByRole('region', { name: '本机服务' });
    const refresh = within(service).getByRole('button', { name: '刷新本机服务状态' });
    await waitFor(() => expect(service).toHaveTextContent('正在等网络'));
    await userEvent.click(refresh);
    expect(refresh).toBeDisabled();
    expect(service).toHaveTextContent('正在读取');
    expect(service).not.toHaveTextContent(/正在等网络|检查网络|运行中|重新打开/);
    await act(async () => finish(running));
    expect(refresh).toBeEnabled();
    expect(service).toHaveTextContent('运行中 · 恢复完成');
    expect(service).not.toHaveTextContent(/正在等网络|检查网络|正在读取/);
    expect(status).toHaveBeenCalledTimes(2);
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
